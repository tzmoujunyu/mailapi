package service

import (
	"github.com/QuantumNous/new-api/dto"
	kitdto "github.com/QuantumNous/new-api/relaykit/dto"
	"github.com/gin-gonic/gin"
	"testing"
)

func TestMilvlgRoutingPreservesPinsAndEstablishedSessions(t *testing.T) {
	c, _ := gin.CreateTestContext(nil)
	if MilvlgRoutingBound(c, 0, nil) {
		t.Fatal("unbound request cannot use a free peer")
	}
	RequestPolicy(c).SessionMode = "strict"
	if MilvlgRoutingBound(c, 0, nil) {
		t.Fatal("a new strict session must be able to choose its first channel")
	}
	c.Set(ginKeyChannelAffinityLogInfo, map[string]any{"channel_id": 1})
	if !MilvlgRoutingBound(c, 0, nil) {
		t.Fatal("an existing session was allowed to move")
	}
	if MilvlgRoutingBound(c, 1, nil) {
		t.Fatal("native allowed failover was suppressed")
	}
	GetChannelConstraints(c).AddPin(dto.ChannelPin{ChannelId: 1, Source: dto.PinSourceToken})
	if !MilvlgRoutingBound(c, 1, nil) {
		t.Fatal("a token pin was overridden during retry")
	}
}

func TestMilvlgRoutingDoesNotMoveReferencesToUpstreamStoredState(t *testing.T) {
	c, _ := gin.CreateTestContext(nil)
	for _, request := range []kitdto.Request{
		&kitdto.OpenAIResponsesRequest{PreviousResponseID: "resp_fixture"},
		&kitdto.OpenAIResponsesRequest{Conversation: []byte(`"conv_fixture"`)},
		&kitdto.OpenAIResponsesCompactionRequest{PreviousResponseID: "resp_fixture"},
	} {
		if !MilvlgRoutingBound(c, 0, request) {
			t.Fatal("upstream state reference was allowed to change accounts")
		}
	}
	if MilvlgRoutingBound(c, 0, &kitdto.OpenAIResponsesRequest{}) {
		t.Fatal("new stateless response cannot use routing")
	}
}
