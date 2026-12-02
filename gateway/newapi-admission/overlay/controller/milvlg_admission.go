package controller

import (
	"encoding/json"
	"errors"
	"io"
	"net/http"

	"github.com/QuantumNous/new-api/common"
	"github.com/QuantumNous/new-api/constant"
	"github.com/QuantumNous/new-api/middleware"
	"github.com/QuantumNous/new-api/model"
	"github.com/QuantumNous/new-api/pkg/milvlgadmission"
	"github.com/QuantumNous/new-api/pkg/milvlgbridge"
	relaycommon "github.com/QuantumNous/new-api/relay/common"
	"github.com/QuantumNous/new-api/relaykit/types"
	"github.com/QuantumNous/new-api/service"
	"github.com/gin-gonic/gin"
	"gorm.io/gorm"
	"gorm.io/gorm/clause"
)

const admissionOption = "MilvlgAdmissionV1"

var admissionManager *milvlgadmission.Manager

func InitMilvlgAdmission() error {
	doc := milvlgadmission.Document{Config: milvlgadmission.DefaultConfig()}
	var option model.Option
	err := model.DB.Where(&model.Option{Key: admissionOption}).First(&option).Error
	if err != nil && !errors.Is(err, gorm.ErrRecordNotFound) {
		return err
	}
	if err == nil {
		if err = json.Unmarshal([]byte(option.Value), &doc); err != nil {
			return err
		}
	}
	admissionManager, err = milvlgadmission.New(doc)
	return err
}

func GetMilvlgAdmission(c *gin.Context) {
	c.Header("Cache-Control", "no-store, private")
	c.JSON(http.StatusOK, gin.H{"success": true, "data": admissionManager.Snapshot()})
}

func UpdateMilvlgAdmission(c *gin.Context) {
	var body struct {
		ExpectedRevision uint64                 `json:"expected_revision"`
		Config           milvlgadmission.Config `json:"config"`
	}
	decoder := json.NewDecoder(http.MaxBytesReader(c.Writer, c.Request.Body, 256*1024))
	decoder.DisallowUnknownFields()
	if err := decoder.Decode(&body); err != nil {
		c.JSON(400, gin.H{"success": false, "message": "invalid concurrency settings"})
		return
	}
	if err := decoder.Decode(new(any)); !errors.Is(err, io.EOF) {
		c.JSON(400, gin.H{"success": false, "message": "invalid concurrency settings"})
		return
	}
	if err := milvlgadmission.Validate(body.Config); err != nil {
		c.JSON(400, gin.H{"success": false, "message": err.Error()})
		return
	}
	ids := []int{}
	for _, pool := range body.Config.Pools {
		ids = append(ids, pool.Channels...)
	}
	if len(ids) > 0 {
		var count int64
		if err := model.DB.Model(&model.Channel{}).Where("id IN ?", ids).Count(&count).Error; err != nil {
			c.JSON(503, gin.H{"success": false, "message": "cannot validate capacity pool channels"})
			return
		}
		if int(count) != len(ids) {
			c.JSON(400, gin.H{"success": false, "message": "capacity pool contains an unknown channel"})
			return
		}
	}
	err := admissionManager.Apply(body.ExpectedRevision, body.Config, func(doc milvlgadmission.Document) error {
		raw, err := json.Marshal(doc)
		if err != nil {
			return err
		}
		option := model.Option{Key: admissionOption, Value: string(raw)}
		return model.DB.Clauses(clause.OnConflict{Columns: []clause.Column{{Name: "key"}}, DoUpdates: clause.AssignmentColumns([]string{"value"})}).Create(&option).Error
	})
	if err != nil {
		status := 503
		if errors.Is(err, milvlgadmission.ErrConflict) {
			status = 409
		}
		c.JSON(status, gin.H{"success": false, "message": err.Error()})
		return
	}
	GetMilvlgAdmission(c)
}

// Selection and reservation happen together before the upstream attempt. The
// caller defers release across all later preparation, error and stream paths.
func acquireMilvlgAdmission(c *gin.Context, info *relaycommon.RelayInfo, original *model.Channel) (*model.Channel, func(), *types.NewAPIError) {
	var priced map[int]bool
	if c.GetBool("milvlg_internal_cost") {
		var err error
		priced, err = milvlgbridge.Channels(c.GetString("milvlg_priced_channels"))
		if err != nil {
			return nil, nil, admissionError(c, err)
		}
	}
	if !admissionManager.Enabled() && priced == nil {
		return original, func() {}, nil
	}
	bound := service.MilvlgRoutingBound(c, info.RetryIndex, info.Request)
	candidates := []milvlgadmission.Candidate{{Channel: original.Id, Weight: 1}}
	if !bound {
		var err error
		candidates, err = model.MilvlgRoutingPeers(info.UsingGroup, info.OriginModelName, original.Id, service.GetChannelConstraints(c).Filters)
		if err != nil {
			return nil, nil, admissionError(c, errors.New("admission_candidates_unavailable"))
		}
	}
	if priced != nil {
		filtered := make([]milvlgadmission.Candidate, 0, len(candidates))
		for _, candidate := range candidates {
			if priced[candidate.Channel] {
				filtered = append(filtered, candidate)
			}
		}
		candidates = filtered
		if len(candidates) == 0 {
			return nil, nil, admissionError(c, errors.New("price_unconfirmed"))
		}
	}
	channelID, release, err := admissionManager.AcquireAny(c.Request.Context(), c.GetInt("id"), candidates)
	if err == nil {
		channel, lookupErr := model.CacheGetChannel(channelID)
		if lookupErr != nil || channel.Status != common.ChannelStatusEnabled {
			release()
			return nil, nil, admissionError(c, errors.New("admission_channel_changed"))
		}
		if !bound {
			current, err := model.MilvlgRoutingPeers(info.UsingGroup, info.OriginModelName, original.Id, service.GetChannelConstraints(c).Filters)
			eligible := false
			for _, peer := range current {
				eligible = eligible || peer.Channel == channelID
			}
			if err != nil || !eligible {
				release()
				return nil, nil, admissionError(c, errors.New("admission_channel_changed"))
			}
		}
		if ok, _ := model.ChannelSatisfiesFilters(channel, info.OriginModelName, service.GetChannelConstraints(c).Filters); !ok {
			release()
			return nil, nil, admissionError(c, errors.New("admission_channel_changed"))
		}
		if channelID != original.Id {
			common.SetContextKey(c, constant.ContextKeyChannelOrganization, "")
			if setupErr := middleware.SetupContextForSelectedChannel(c, channel, info.OriginModelName); setupErr != nil {
				release()
				return nil, nil, setupErr
			}
			service.RequestPolicy(c).AddEvent(service.PolicyEvent{ChannelID: channelID, Decision: service.PolicyDecision{Action: "reroute", Reason: "available_shared_capacity", Source: "admission"}})
		}
		return channel, release, nil
	}
	return nil, nil, admissionError(c, err)
}

func admissionError(c *gin.Context, err error) *types.NewAPIError {
	status := http.StatusServiceUnavailable
	if errors.Is(err, milvlgadmission.ErrFull) || errors.Is(err, milvlgadmission.ErrTimeout) {
		status = http.StatusTooManyRequests
	}
	if errors.Is(err, milvlgadmission.ErrUnmapped) {
		status = http.StatusServiceUnavailable
	}
	if errors.Is(err, c.Request.Context().Err()) {
		status = http.StatusRequestTimeout
	}
	if status == http.StatusTooManyRequests {
		c.Header("Retry-After", "1")
	}
	return types.NewErrorWithStatusCode(err, types.ErrorCode(err.Error()), status, types.ErrOptionWithSkipRetry())
}
