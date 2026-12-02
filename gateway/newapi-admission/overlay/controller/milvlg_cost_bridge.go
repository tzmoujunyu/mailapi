package controller

import (
	"encoding/json"
	"errors"
	"io"
	"net/http"

	"github.com/QuantumNous/new-api/model"
	"github.com/QuantumNous/new-api/pkg/milvlgbridge"
	"github.com/gin-gonic/gin"
	"gorm.io/gorm"
	"gorm.io/gorm/clause"
)

const bridgeOption = "MilvlgCostBridgeV1"

func InitMilvlgCostBridge() error {
	var option model.Option
	err := model.DB.Where(&model.Option{Key: bridgeOption}).First(&option).Error
	if errors.Is(err, gorm.ErrRecordNotFound) {
		return nil
	}
	if err != nil {
		return err
	}
	return milvlgbridge.Configure("", option.Value, func() error { return nil })
}

func GetMilvlgCostBridge(c *gin.Context) {
	c.Header("Cache-Control", "no-store, private")
	c.JSON(200, gin.H{"success": true, "data": gin.H{"token_hash": milvlgbridge.Hash(), "version": 1}})
}

func UpdateMilvlgCostBridge(c *gin.Context) {
	var body struct {
		ExpectedHash string `json:"expected_hash"`
		TokenHash    string `json:"token_hash"`
	}
	decoder := json.NewDecoder(http.MaxBytesReader(c.Writer, c.Request.Body, 4096))
	decoder.DisallowUnknownFields()
	if err := decoder.Decode(&body); err != nil {
		c.JSON(400, gin.H{"success": false})
		return
	}
	if err := decoder.Decode(new(any)); !errors.Is(err, io.EOF) {
		c.JSON(400, gin.H{"success": false})
		return
	}
	err := milvlgbridge.Configure(body.ExpectedHash, body.TokenHash, func() error {
		option := model.Option{Key: bridgeOption, Value: body.TokenHash}
		return model.DB.Clauses(clause.OnConflict{Columns: []clause.Column{{Name: "key"}}, DoUpdates: clause.AssignmentColumns([]string{"value"})}).Create(&option).Error
	})
	if err != nil {
		c.JSON(409, gin.H{"success": false, "message": "metering configuration not saved"})
		return
	}
	GetMilvlgCostBridge(c)
}
