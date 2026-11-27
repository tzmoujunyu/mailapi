package milvlgadmission

import (
	"context"
	"errors"
	"sync"
	"testing"
	"time"
)

func fixture(t *testing.T, user, pool int) *Manager {
	t.Helper()
	c := DefaultConfig()
	c.Enabled = true
	c.UserLimit = user
	c.UserQueueLimit = 16
	c.WaitMS = 1500
	c.Pools = []Pool{{ID: "shared", Name: "Shared upstream account", Limit: pool, Channels: []int{1, 2}}, {ID: "independent", Name: "Independent", Limit: 2, Channels: []int{3}}}
	m, err := New(Document{Config: c})
	if err != nil {
		t.Fatal(err)
	}
	return m
}
func waitFor(t *testing.T, condition func() bool) {
	t.Helper()
	deadline := time.Now().Add(time.Second)
	for time.Now().Before(deadline) {
		if condition() {
			return
		}
		time.Sleep(time.Millisecond)
	}
	t.Fatal("condition did not become true")
}
func take(t *testing.T, m *Manager, uid, ch int) func() {
	t.Helper()
	r, err := m.Acquire(context.Background(), uid, ch)
	if err != nil {
		t.Fatal(err)
	}
	return r
}

func TestUserLimitCombinesChannelsAndKeys(t *testing.T) {
	m := fixture(t, 1, 5)
	first := take(t, m, 1, 1)
	defer first()
	done := make(chan func(), 1)
	go func() {
		r, e := m.Acquire(context.Background(), 1, 2)
		if e == nil {
			done <- r
		}
	}()
	waitFor(t, func() bool { return m.Snapshot().Waiting == 1 })
	other := take(t, m, 2, 1)
	other()
	if m.Snapshot().Users[1].Active != 1 {
		t.Fatal("one user's distinct keys exceeded the limit")
	}
	first()
	select {
	case r := <-done:
		r()
	case <-time.After(time.Second):
		t.Fatal("user capacity not released")
	}
	first()
	if m.Snapshot().Active != 0 {
		t.Fatal("release must be idempotent")
	}
}

func TestSharedPoolAndIndependentPool(t *testing.T) {
	m := fixture(t, 4, 1)
	first := take(t, m, 1, 1)
	done := make(chan func(), 1)
	go func() {
		r, e := m.Acquire(context.Background(), 2, 2)
		if e == nil {
			done <- r
		}
	}()
	waitFor(t, func() bool { return m.Snapshot().Waiting == 1 })
	third := take(t, m, 3, 3)
	third()
	if m.Snapshot().Pools["shared"].Active != 1 {
		t.Fatal("two channels did not share a capacity budget")
	}
	first()
	select {
	case r := <-done:
		r()
	case <-time.After(time.Second):
		t.Fatal("shared capacity not released")
	}
}

func TestFairRoundRobinKeepsEachUserFIFO(t *testing.T) {
	m := fixture(t, 4, 1)
	first := take(t, m, 9, 1)
	type result struct {
		id      int
		release func()
	}
	grants := make(chan result, 6)
	for i, uid := range []int{1, 1, 1, 2, 2, 3} {
		go func(id, user int) {
			r, e := m.Acquire(context.Background(), user, 1)
			if e == nil {
				grants <- result{id, r}
			}
		}(i, uid)
		waiting := i + 1
		waitFor(t, func() bool { return m.Snapshot().Waiting == waiting })
	}
	first()
	for _, want := range []int{0, 3, 5, 1, 4, 2} {
		select {
		case got := <-grants:
			if got.id != want {
				t.Fatalf("grant %d, wanted %d", got.id, want)
			}
			got.release()
		case <-time.After(time.Second):
			t.Fatal("fair queue stalled")
		}
	}
	if s := m.Snapshot(); s.Active != 0 || s.Waiting != 0 {
		t.Fatal(s)
	}
}

func TestQueueBoundsTimeoutCancellationAndUnassignedChannels(t *testing.T) {
	m := fixture(t, 1, 1)
	c := m.Snapshot().Config
	c.QueueLimit = 2
	c.UserQueueLimit = 1
	c.WaitMS = 120
	if e := m.Apply(0, c, func(Document) error { return nil }); e != nil {
		t.Fatal(e)
	}
	first := take(t, m, 1, 1)
	defer first()
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan error, 1)
	go func() { _, e := m.Acquire(ctx, 1, 1); done <- e }()
	waitFor(t, func() bool { return m.Snapshot().Waiting == 1 })
	if _, e := m.Acquire(context.Background(), 1, 2); !errors.Is(e, ErrFull) {
		t.Fatal(e)
	}
	cancel()
	if e := <-done; !errors.Is(e, context.Canceled) {
		t.Fatal(e)
	}
	if _, e := m.Acquire(context.Background(), 2, 2); !errors.Is(e, ErrTimeout) {
		t.Fatal(e)
	}
	if _, e := m.Acquire(context.Background(), 2, 999); !errors.Is(e, ErrUnmapped) {
		t.Fatal(e)
	}
	first()
	if s := m.Snapshot(); s.Active != 0 || s.Waiting != 0 {
		t.Fatal(s)
	}
}

func TestConfigurationPersistenceRevisionAndBusyPoolAssignments(t *testing.T) {
	m := fixture(t, 4, 3)
	first := take(t, m, 1, 1)
	c := m.Snapshot().Config
	c.Pools[0].Limit = 1
	if e := m.Apply(0, c, func(Document) error { return errors.New("disk unavailable") }); e == nil {
		t.Fatal("failed persistence published settings")
	}
	if m.Snapshot().Config.Pools[0].Limit != 3 {
		t.Fatal("failed save changed limits")
	}
	if e := m.Apply(0, c, func(Document) error { return nil }); e != nil {
		t.Fatal(e)
	}
	if m.Snapshot().Active != 1 {
		t.Fatal("lowering a limit interrupted a request")
	}
	if e := m.Apply(0, c, func(Document) error { return nil }); !errors.Is(e, ErrConflict) {
		t.Fatal(e)
	}
	c.Pools[0].Channels = []int{2}
	if e := m.Apply(1, c, func(Document) error { return nil }); !errors.Is(e, ErrConflict) {
		t.Fatal(e)
	}
	first()
	if e := m.Apply(1, c, func(Document) error { return nil }); e != nil {
		t.Fatal(e)
	}
	c.UserLimits[7] = 1
	if _, ok := m.Snapshot().Config.UserLimits[7]; ok {
		t.Fatal("caller mutated live settings")
	}
}

func TestConcurrentCancellationAndReleaseDoNotLeakOrExceedLimits(t *testing.T) {
	m := fixture(t, 2, 3)
	var workers sync.WaitGroup
	for i := 0; i < 200; i++ {
		workers.Add(1)
		go func(id int) {
			defer workers.Done()
			ctx, cancel := context.WithTimeout(context.Background(), time.Duration(3+id%8)*time.Millisecond)
			defer cancel()
			r, e := m.Acquire(ctx, 1+id%12, 1+id%2)
			if e == nil {
				time.Sleep(time.Millisecond)
				r()
				r()
			}
		}(i)
	}
	finished := make(chan struct{})
	go func() { workers.Wait(); close(finished) }()
	for {
		select {
		case <-finished:
			s := m.Snapshot()
			if s.Active != 0 || s.Waiting != 0 {
				t.Fatal(s)
			}
			return
		default:
			s := m.Snapshot()
			if s.Pools["shared"].Active > 3 {
				t.Fatal("pool budget exceeded")
			}
			for _, u := range s.Users {
				if u.Active > 2 {
					t.Fatal("user budget exceeded")
				}
			}
			time.Sleep(time.Millisecond)
		}
	}
}

func TestConfigRejectsInvalidAndDuplicatedCapacityDimensions(t *testing.T) {
	for _, mutate := range []func(*Config){func(c *Config) { c.UserLimit = 0 }, func(c *Config) { c.WaitMS = 0 }, func(c *Config) { c.QueueLimit = -1 }, func(c *Config) { c.UserLimits[0] = 1 }, func(c *Config) { c.Pools[1].Channels = []int{2} }, func(c *Config) { c.Pools[0].ID = "../bad" }} {
		c := fixture(t, 4, 2).Snapshot().Config
		mutate(&c)
		if Validate(c) == nil {
			t.Fatal("invalid limits accepted")
		}
	}
}

func TestExpiredQueueCannotBeAdmittedByASlowConfigurationSave(t *testing.T) {
	m := fixture(t, 4, 1)
	c := m.Snapshot().Config
	c.WaitMS = 100
	if err := m.Apply(0, c, func(Document) error { return nil }); err != nil {
		t.Fatal(err)
	}
	first := take(t, m, 1, 1)
	defer first()
	done := make(chan error, 1)
	go func() {
		r, e := m.Acquire(context.Background(), 2, 1)
		if e == nil {
			r()
		}
		done <- e
	}()
	waitFor(t, func() bool { return m.Snapshot().Waiting == 1 })
	c.Pools[0].Limit = 2
	if err := m.Apply(1, c, func(Document) error { time.Sleep(150 * time.Millisecond); return nil }); err != nil {
		t.Fatal(err)
	}
	if err := <-done; !errors.Is(err, ErrTimeout) {
		t.Fatal(err)
	}
	if m.Snapshot().Counters.Admitted != 1 {
		t.Fatal("an expired queued request reached the upstream")
	}
}
