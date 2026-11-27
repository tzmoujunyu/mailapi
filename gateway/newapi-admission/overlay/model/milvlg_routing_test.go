package model

import (
	"slices"
	"testing"

	"github.com/QuantumNous/new-api/common"
	"github.com/QuantumNous/new-api/constant"
	"github.com/QuantumNous/new-api/dto"
	"github.com/glebarez/sqlite"
	"gorm.io/gorm"
)

func TestMilvlgPeersPreserveNativeEligibilityInCacheAndDatabase(t *testing.T) {
	for _, cached := range []bool{true, false} {
		t.Run(map[bool]string{true: "cache", false: "database"}[cached], func(t *testing.T) {
			oldEnabled, oldDB, oldGroupCol := common.MemoryCacheEnabled, DB, commonGroupCol
			oldChannels, oldGroups := channelsIDM, group2model2channels
			t.Cleanup(func() {
				common.MemoryCacheEnabled, DB, commonGroupCol = oldEnabled, oldDB, oldGroupCol
				channelsIDM, group2model2channels = oldChannels, oldGroups
			})
			common.MemoryCacheEnabled = cached
			priority, lower, weight, zero := int64(5), int64(4), uint(1), uint(0)
			mapping := `{"gpt-4o-mini":"different-model"}`
			channelsIDM = map[int]*Channel{}
			for id := 1; id <= 9; id++ {
				channelsIDM[id] = &Channel{Id: id, Type: constant.ChannelTypeOpenAI, Key: "fixture", Status: common.ChannelStatusEnabled, Priority: &priority, Weight: &weight}
			}
			channelsIDM[3].Priority = &lower
			channelsIDM[4].Status = common.ChannelStatusManuallyDisabled
			channelsIDM[5].ModelMapping = &mapping
			channelsIDM[6].Type = constant.ChannelTypeGemini
			channelsIDM[9].Weight = &zero
			group2model2channels = map[string]map[string][]int{"default": {"gpt-4o-mini": {1, 2, 3, 4, 5, 6, 9}, "other": {7}}, "private": {"gpt-4o-mini": {8}}}
			if !cached {
				var err error
				DB, err = gorm.Open(sqlite.Open("file:"+t.TempDir()+"/routing.db"), &gorm.Config{})
				if err != nil {
					t.Fatal(err)
				}
				commonGroupCol = "`group`"
				if err := DB.AutoMigrate(&Channel{}, &Ability{}); err != nil {
					t.Fatal(err)
				}
				for id, ch := range channelsIDM {
					if err := DB.Create(ch).Error; err != nil {
						t.Fatal(err)
					}
					group, modelName := "default", "gpt-4o-mini"
					if id == 7 {
						modelName = "other"
					}
					if id == 8 {
						group = "private"
					}
					if err := DB.Create(&Ability{Group: group, Model: modelName, ChannelId: id, Enabled: ch.Status == common.ChannelStatusEnabled, Priority: ch.Priority, Weight: *ch.Weight}).Error; err != nil {
						t.Fatal(err)
					}
				}
			}
			peers, err := MilvlgRoutingPeers("default", "gpt-4o-mini", 1, []dto.ChannelFilter{{Kind: dto.FilterRequestPath, RequestPath: "/v1/chat/completions"}})
			if err != nil {
				t.Fatal(err)
			}
			ids := []int{}
			for _, peer := range peers {
				ids = append(ids, peer.Channel)
			}
			want := []int{1, 2}
			if !cached {
				want = append(want, 9)
			}
			slices.Sort(ids)
			if !slices.Equal(ids, want) {
				t.Fatalf("ineligible model/group/priority/adapter/mapping/weight peer: got %v want %v", ids, want)
			}
			if peers, err := MilvlgRoutingPeers("private", "gpt-4o-mini", 1, nil); err != nil || len(peers) != 0 {
				t.Fatal("routing crossed a native group boundary", peers, err)
			}
		})
	}
}
