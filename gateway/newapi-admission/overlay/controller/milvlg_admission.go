package controller

import (
	"encoding/json"
	"errors"
	"io"
	"net/http"

	"github.com/QuantumNous/new-api/model"
	"github.com/QuantumNous/new-api/pkg/milvlgadmission"
	"github.com/QuantumNous/new-api/relaykit/types"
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

// Called after the native router selected a channel, once for each upstream attempt.
// The caller defers release until the handler has finished consuming its response.
func acquireMilvlgAdmission(c *gin.Context, channel int) (func(), *types.NewAPIError) {
	release, err := admissionManager.Acquire(c.Request.Context(), c.GetInt("id"), channel)
	if err == nil {
		return release, nil
	}
	status := http.StatusTooManyRequests
	if errors.Is(err, milvlgadmission.ErrUnmapped) {
		status = http.StatusServiceUnavailable
	}
	if errors.Is(err, c.Request.Context().Err()) {
		status = http.StatusRequestTimeout
	}
	if status == http.StatusTooManyRequests {
		c.Header("Retry-After", "1")
	}
	return nil, types.NewErrorWithStatusCode(err, types.ErrorCode(err.Error()), status, types.ErrOptionWithSkipRetry())
}
