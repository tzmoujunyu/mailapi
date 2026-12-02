package middleware

import (
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"net/http/httptest"
	"testing"

	"github.com/QuantumNous/new-api/common"
	"github.com/QuantumNous/new-api/pkg/milvlgbridge"
	"github.com/gin-gonic/gin"
)

func TestMilvlgBridgeHeadersAreAuthenticatedAndRemoved(t *testing.T) {
	secret := "fixture-proof-012345678901234567890123456789"
	sum := sha256.Sum256([]byte(secret))
	hash := hex.EncodeToString(sum[:])
	if err := milvlgbridge.Configure("", hash, func() error { return nil }); err != nil {
		t.Fatal(err)
	}
	defer milvlgbridge.Configure(hash, "", func() error { return nil })
	gin.SetMode(gin.TestMode)
	for _, proof := range []string{secret, "forged-proof-012345678901234567890123456789", ""} {
		router := gin.New()
		router.Use(RequestId())
		router.POST("/v1/chat/completions", func(c *gin.Context) {
			for _, name := range []string{"X-Milvlg-Metering-Proof", "X-Milvlg-Trace-Id", "X-Milvlg-Priced-Channels"} {
				if c.GetHeader(name) != "" {
					t.Errorf("internal header retained: %s", name)
				}
			}
			c.JSON(200, gin.H{"trusted": c.GetBool("milvlg_internal_cost"), "trace": c.GetString(common.RequestIdKey), "channels": c.GetString("milvlg_priced_channels")})
		})
		request := httptest.NewRequest("POST", "/v1/chat/completions", nil)
		trace := "mw_0123456789abcdef0123456789abcdef"
		request.Header.Set("X-Milvlg-Metering-Proof", proof)
		request.Header.Set("X-Milvlg-Trace-Id", trace)
		request.Header.Set("X-Milvlg-Priced-Channels", "1,2")
		response := httptest.NewRecorder()
		router.ServeHTTP(response, request)
		var result struct {
			Trusted  bool   `json:"trusted"`
			Trace    string `json:"trace"`
			Channels string `json:"channels"`
		}
		if err := json.Unmarshal(response.Body.Bytes(), &result); err != nil {
			t.Fatal(err)
		}
		if result.Trusted != (proof == secret) {
			t.Fatal("proof authentication mismatch")
		}
		if proof == secret {
			if result.Trace != trace || result.Channels != "1,2" {
				t.Fatal("trusted trace lost")
			}
		} else if result.Trace == trace || result.Channels != "" {
			t.Fatal("caller supplied metering state accepted")
		}
	}
}
