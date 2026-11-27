package service

import (
	"github.com/QuantumNous/new-api/relaykit/dto"
	"github.com/gin-gonic/gin"
)

// A capacity decision must not override a token/task pin or an already-used
// session binding. A new session may still choose its first channel by capacity.
func MilvlgRoutingBound(c *gin.Context, retry int, request dto.Request) bool {
	if _, found, _ := GetChannelConstraints(c).ResolvedPin(); found {
		return true
	}
	switch request := request.(type) {
	case *dto.OpenAIResponsesRequest:
		if request.PreviousResponseID != "" || len(request.Conversation) > 0 && string(request.Conversation) != "null" {
			return true
		}
	case *dto.OpenAIResponsesCompactionRequest:
		if request.PreviousResponseID != "" {
			return true
		}
	}
	_, affinityUsed := c.Get(ginKeyChannelAffinityLogInfo)
	return retry == 0 && affinityUsed
}
