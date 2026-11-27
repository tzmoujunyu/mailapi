// Package milvlgadmission controls in-flight relay attempts in one gateway process.
package milvlgadmission

import (
	"context"
	"errors"
	"math/rand/v2"
	"regexp"
	"slices"
	"strings"
	"sync"
	"time"
)

var (
	ErrFull     = errors.New("admission_queue_full")
	ErrTimeout  = errors.New("admission_queue_timeout")
	ErrUnmapped = errors.New("admission_channel_unassigned")
	ErrConflict = errors.New("admission_settings_changed_or_busy")
	idPattern   = regexp.MustCompile(`^[a-zA-Z0-9_-]{1,48}$`)
)

type Pool struct {
	ID       string `json:"id"`
	Name     string `json:"name"`
	Limit    int    `json:"limit"`
	Channels []int  `json:"channels"`
}

type Config struct {
	Enabled        bool        `json:"enabled"`
	UserLimit      int         `json:"user_limit"`
	UserLimits     map[int]int `json:"user_limits"`
	QueueLimit     int         `json:"queue_limit"`
	UserQueueLimit int         `json:"user_queue_limit"`
	WaitMS         int         `json:"wait_ms"`
	Pools          []Pool      `json:"pools"`
}

type Document struct {
	Revision uint64 `json:"revision"`
	Config   Config `json:"config"`
}

func DefaultConfig() Config {
	return Config{UserLimit: 0, UserLimits: map[int]int{}, QueueLimit: 64, UserQueueLimit: 4, WaitMS: 5000, Pools: []Pool{}}
}

func Validate(c Config) error {
	if c.UserLimit < 0 || c.UserLimit > 1000 || c.QueueLimit < 0 || c.QueueLimit > 10000 || c.UserQueueLimit < 0 || c.UserQueueLimit > 1000 || c.WaitMS < 100 || c.WaitMS > 30000 || len(c.UserLimits) > 10000 || len(c.Pools) > 1000 {
		return errors.New("invalid admission limits")
	}
	for uid, limit := range c.UserLimits {
		if uid < 1 || limit < 0 || limit > 1000 {
			return errors.New("invalid user concurrency limit")
		}
	}
	ids, channels := map[string]bool{}, map[int]bool{}
	for _, p := range c.Pools {
		if !idPattern.MatchString(p.ID) || ids[p.ID] || strings.TrimSpace(p.Name) == "" || len([]rune(p.Name)) > 80 || p.Limit < 1 || p.Limit > 10000 || len(p.Channels) == 0 || len(p.Channels) > 10000 {
			return errors.New("invalid capacity pool")
		}
		ids[p.ID] = true
		for _, id := range p.Channels {
			if id < 1 || channels[id] {
				return errors.New("a channel must belong to exactly one capacity pool")
			}
			channels[id] = true
		}
		if len(channels) > 10000 {
			return errors.New("too many capacity pool channels")
		}
	}
	if c.Enabled && len(c.Pools) == 0 {
		return errors.New("assign channels to capacity pools before enabling")
	}
	return nil
}

func clone(c Config) Config {
	users := make(map[int]int, len(c.UserLimits))
	for id, limit := range c.UserLimits {
		users[id] = limit
	}
	c.UserLimits = users
	c.Pools = slices.Clone(c.Pools)
	for i := range c.Pools {
		c.Pools[i].Channels = slices.Clone(c.Pools[i].Channels)
	}
	return c
}

type waiter struct {
	user, channel int
	candidates    []Candidate
	pool          string
	start         time.Time
	deadline      time.Time
	ctx           context.Context
	ready         chan struct{}
	state         int // 0 queued, 1 admitted, 2 removed/released
}

// Candidates have already passed the native router's model, group and pin rules.
type Candidate struct {
	Channel int
	Weight  int
}

type Counts struct {
	Active  int `json:"active"`
	Waiting int `json:"waiting"`
}
type Counters struct {
	Admitted  uint64 `json:"admitted"`
	Rerouted  uint64 `json:"rerouted"`
	Rejected  uint64 `json:"rejected"`
	Timeouts  uint64 `json:"timeouts"`
	Cancelled uint64 `json:"cancelled"`
	WaitMS    int64  `json:"wait_ms"`
	MaxWaitMS int64  `json:"max_wait_ms"`
}
type Snapshot struct {
	Document
	Active   int               `json:"active"`
	Waiting  int               `json:"waiting"`
	Users    map[int]Counts    `json:"users"`
	Pools    map[string]Counts `json:"pools"`
	Counters Counters          `json:"counters"`
}

type Manager struct {
	mu              sync.Mutex
	doc             Document
	channels        map[int]string
	limits          map[string]int
	queues          map[int][]*waiter
	order           []int
	users           map[int]int
	pools           map[string]int
	activeChannels  map[int]int
	active, waiting int
	counters        Counters
}

func New(d Document) (*Manager, error) {
	if err := Validate(d.Config); err != nil {
		return nil, err
	}
	m := &Manager{queues: map[int][]*waiter{}, users: map[int]int{}, pools: map[string]int{}, activeChannels: map[int]int{}}
	m.configure(d)
	return m, nil
}

func (m *Manager) configure(d Document) {
	m.doc = Document{Revision: d.Revision, Config: clone(d.Config)}
	m.channels = map[int]string{}
	m.limits = map[string]int{}
	for _, p := range d.Config.Pools {
		m.limits[p.ID] = p.Limit
		for _, id := range p.Channels {
			m.channels[id] = p.ID
		}
	}
}

// Apply persists before publishing. Running requests are never interrupted.
func (m *Manager) Apply(expected uint64, c Config, persist func(Document) error) error {
	if err := Validate(c); err != nil {
		return err
	}
	m.mu.Lock()
	defer m.mu.Unlock()
	if expected != m.doc.Revision {
		return ErrConflict
	}
	channels := map[int]string{}
	for _, p := range c.Pools {
		for _, id := range p.Channels {
			channels[id] = p.ID
		}
	}
	if c.Enabled != m.doc.Config.Enabled && (m.active > 0 || m.waiting > 0) {
		return ErrConflict
	}
	for id, count := range m.activeChannels {
		if count > 0 && channels[id] != m.channels[id] {
			return ErrConflict
		}
	}
	for _, q := range m.queues {
		for _, w := range q {
			for _, candidate := range w.candidates {
				if channels[candidate.Channel] != m.channels[candidate.Channel] {
					return ErrConflict
				}
			}
		}
	}
	d := Document{Revision: m.doc.Revision + 1, Config: clone(c)}
	if err := persist(d); err != nil {
		return err
	}
	m.configure(d)
	m.drain()
	return nil
}

func (m *Manager) Enabled() bool {
	m.mu.Lock()
	defer m.mu.Unlock()
	return m.doc.Config.Enabled
}

// Choose and reserve under the same lock: a burst cannot all pick one free slot.
// Pool utilization is compared as a fraction, so larger pools receive more work.
// Equal-utilization candidates retain weighted random channel selection.
func (m *Manager) choose(w *waiter) (int, string) {
	channel, pool, weight := 0, "", float64(0)
	for _, candidate := range w.candidates {
		p := m.channels[candidate.Channel]
		if m.pools[p] >= m.limits[p] {
			continue
		}
		comparison := -1
		if channel != 0 {
			comparison = m.pools[p]*m.limits[pool] - m.pools[pool]*m.limits[p]
		}
		if comparison > 0 {
			continue
		}
		if comparison < 0 {
			weight = 0
		}
		n := float64(max(candidate.Weight, 1))
		weight += n
		if rand.Float64()*weight < n {
			channel, pool = candidate.Channel, p
		}
	}
	return channel, pool
}

func (m *Manager) userLimit(id int) int {
	if n, ok := m.doc.Config.UserLimits[id]; ok {
		return n
	}
	return m.doc.Config.UserLimit
}

// drain visits each waiting user once per round; requests within a user stay FIFO.
// A saturated pool does not block eligible requests from other users/pools.
func (m *Manager) drain() {
	for len(m.order) > 0 {
		progress := false
		for attempts := len(m.order); attempts > 0; attempts-- {
			uid := m.order[0]
			m.order = m.order[1:]
			q := m.queues[uid]
			w := q[0]
			if w.ctx.Err() != nil || !time.Now().Before(w.deadline) {
				m.remove(w)
				q = m.queues[uid]
				if len(q) > 0 {
					m.order = append(m.order, uid)
				}
				progress = true
				continue
			}
			if limit := m.userLimit(uid); limit > 0 && m.users[uid] >= limit {
				m.order = append(m.order, uid)
				continue
			}
			channel, pool := m.choose(w)
			if channel == 0 {
				m.order = append(m.order, uid)
				continue
			}
			m.queues[uid] = q[1:]
			if len(q) > 1 {
				m.order = append(m.order, uid)
			} else {
				delete(m.queues, uid)
			}
			w.state = 1
			if channel != w.candidates[0].Channel {
				m.counters.Rerouted++
			}
			w.channel, w.pool = channel, pool
			m.waiting--
			m.active++
			m.users[uid]++
			m.pools[w.pool]++
			m.activeChannels[w.channel]++
			m.counters.Admitted++
			wait := time.Since(w.start).Milliseconds()
			m.counters.WaitMS += wait
			if wait > m.counters.MaxWaitMS {
				m.counters.MaxWaitMS = wait
			}
			close(w.ready)
			progress = true
			break
		}
		if !progress {
			return
		}
	}
}

// remove is called with the lock held. It is idempotent across cancellation and release races.
func (m *Manager) remove(w *waiter) {
	if w.state == 2 {
		return
	}
	if w.state == 1 {
		m.active--
		m.users[w.user]--
		m.pools[w.pool]--
		m.activeChannels[w.channel]--
		if m.users[w.user] == 0 {
			delete(m.users, w.user)
		}
		if m.pools[w.pool] == 0 {
			delete(m.pools, w.pool)
		}
		if m.activeChannels[w.channel] == 0 {
			delete(m.activeChannels, w.channel)
		}
	} else {
		q := m.queues[w.user]
		for i, item := range q {
			if item == w {
				m.queues[w.user] = append(q[:i], q[i+1:]...)
				break
			}
		}
		m.waiting--
		if len(m.queues[w.user]) == 0 {
			delete(m.queues, w.user)
			m.order = slices.DeleteFunc(m.order, func(id int) bool { return id == w.user })
		}
	}
	w.state = 2
}

func (m *Manager) Acquire(ctx context.Context, user, channel int) (func(), error) {
	_, release, err := m.AcquireAny(ctx, user, []Candidate{{Channel: channel, Weight: 1}})
	return release, err
}

func (m *Manager) AcquireAny(ctx context.Context, user int, candidates []Candidate) (int, func(), error) {
	m.mu.Lock()
	if err := ctx.Err(); err != nil {
		m.mu.Unlock()
		return 0, nil, err
	}
	if len(candidates) == 0 || len(candidates) > 10000 {
		m.mu.Unlock()
		return 0, nil, ErrUnmapped
	}
	if !m.doc.Config.Enabled {
		m.mu.Unlock()
		return candidates[0].Channel, func() {}, nil
	}
	eligible := make([]Candidate, 0, len(candidates))
	seen := map[int]bool{}
	for _, candidate := range candidates {
		if _, ok := m.channels[candidate.Channel]; ok && !seen[candidate.Channel] {
			eligible = append(eligible, candidate)
			seen[candidate.Channel] = true
		}
	}
	if len(eligible) == 0 || user < 1 {
		m.counters.Rejected++
		m.mu.Unlock()
		return 0, nil, ErrUnmapped
	}
	start := time.Now()
	w := &waiter{user: user, channel: eligible[0].Channel, pool: m.channels[eligible[0].Channel], candidates: eligible, start: start,
		deadline: start.Add(time.Duration(m.doc.Config.WaitMS) * time.Millisecond), ctx: ctx, ready: make(chan struct{})}
	if len(m.queues[user]) == 0 {
		m.order = append(m.order, user)
	}
	m.queues[user] = append(m.queues[user], w)
	m.waiting++
	m.drain()
	if w.state == 0 && (m.waiting > m.doc.Config.QueueLimit || len(m.queues[user]) > m.doc.Config.UserQueueLimit) {
		m.remove(w)
		m.counters.Rejected++
		m.mu.Unlock()
		return 0, nil, ErrFull
	}
	wait := time.Until(w.deadline)
	m.mu.Unlock()
	timer := time.NewTimer(wait)
	defer timer.Stop()
	release := func() { m.mu.Lock(); defer m.mu.Unlock(); m.remove(w); m.drain() }
	select {
	case <-w.ready:
		if err := ctx.Err(); err != nil {
			release()
			m.mu.Lock()
			m.counters.Cancelled++
			m.mu.Unlock()
			return 0, nil, err
		}
		return w.channel, release, nil
	case <-ctx.Done():
		m.mu.Lock()
		m.remove(w)
		m.counters.Cancelled++
		m.drain()
		m.mu.Unlock()
		return 0, nil, ctx.Err()
	case <-timer.C:
		m.mu.Lock()
		if w.state == 1 {
			m.mu.Unlock()
			if err := ctx.Err(); err != nil {
				release()
				return 0, nil, err
			}
			return w.channel, release, nil
		}
		m.remove(w)
		m.counters.Timeouts++
		m.drain()
		m.mu.Unlock()
		return 0, nil, ErrTimeout
	}
}

func (m *Manager) Snapshot() Snapshot {
	m.mu.Lock()
	defer m.mu.Unlock()
	s := Snapshot{Document: Document{Revision: m.doc.Revision, Config: clone(m.doc.Config)}, Active: m.active, Waiting: m.waiting, Users: map[int]Counts{}, Pools: map[string]Counts{}, Counters: m.counters}
	for uid, count := range m.users {
		s.Users[uid] = Counts{Active: count}
	}
	for uid, q := range m.queues {
		v := s.Users[uid]
		v.Waiting = len(q)
		s.Users[uid] = v
	}
	for _, p := range m.doc.Config.Pools {
		s.Pools[p.ID] = Counts{Active: m.pools[p.ID]}
	}
	for _, q := range m.queues {
		for _, w := range q {
			seen := map[string]bool{}
			for _, candidate := range w.candidates {
				pool := m.channels[candidate.Channel]
				if !seen[pool] {
					v := s.Pools[pool]
					v.Waiting++
					s.Pools[pool] = v
					seen[pool] = true
				}
			}
		}
	}
	return s
}
