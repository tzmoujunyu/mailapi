package middleware

import (
	"context"

	"github.com/QuantumNous/new-api/common"
	"github.com/QuantumNous/new-api/pkg/milvlgbridge"
	"github.com/gin-gonic/gin"
)

func RequestId() func(c *gin.Context) {
	return func(c *gin.Context) {
		id := common.NewRequestId()
		if milvlgbridge.Trusted(c.GetHeader("X-Milvlg-Metering-Proof")) {
			c.Set("milvlg_internal_cost", true)
			c.Set("milvlg_priced_channels", c.GetHeader("X-Milvlg-Priced-Channels"))
			if trace := c.GetHeader("X-Milvlg-Trace-Id"); milvlgbridge.Trace(trace) {
				id = trace
			}
		}
		// Internal proof must never reach a supplier through header passthrough.
		for _, header := range []string{"X-Milvlg-Metering-Proof", "X-Milvlg-Priced-Channels", "X-Milvlg-Trace-Id"} {
			c.Request.Header.Del(header)
		}
		c.Set(common.RequestIdKey, id)
		ctx := context.WithValue(c.Request.Context(), common.RequestIdKey, id)
		c.Request = c.Request.WithContext(ctx)
		c.Header(common.RequestIdKey, id)
		c.Next()
	}
}
