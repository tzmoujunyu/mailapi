package model

import (
	"github.com/QuantumNous/new-api/common"
	"github.com/QuantumNous/new-api/dto"
	"github.com/QuantumNous/new-api/pkg/milvlgadmission"
	"github.com/QuantumNous/new-api/setting/ratio_setting"
)

// MilvlgRoutingPeers stays within the native router's selected group and priority.
// Different adapters or model mappings are not assumed interchangeable.
func MilvlgRoutingPeers(group, modelName string, selected int, filters []dto.ChannelFilter) ([]milvlgadmission.Candidate, error) {
	channels := []*Channel{}
	if common.MemoryCacheEnabled {
		channelSyncLock.RLock()
		defer channelSyncLock.RUnlock()
		ids, _ := filterCandidateIDs(group2model2channels[group][modelName], modelName, filters)
		if len(ids) == 0 {
			ids, _ = filterCandidateIDs(group2model2channels[group][ratio_setting.RoutingMatchModelName(modelName)], modelName, filters)
		}
		for _, id := range ids {
			if ch := channelsIDM[id]; ch != nil {
				channels = append(channels, ch)
			}
		}
	} else {
		var abilities []Ability
		if err := DB.Where(commonGroupCol+" = ? and model = ? and enabled = ?", group, modelName, true).Find(&abilities).Error; err != nil {
			return nil, err
		}
		abilities = filterAbilitiesByConstraints(abilities, modelName, filters)
		if normalized := ratio_setting.RoutingMatchModelName(modelName); len(abilities) == 0 && normalized != modelName {
			if err := DB.Where(commonGroupCol+" = ? and model = ? and enabled = ?", group, normalized, true).Find(&abilities).Error; err != nil {
				return nil, err
			}
			abilities = filterAbilitiesByConstraints(abilities, modelName, filters)
		}
		for _, ability := range abilities {
			ch, err := GetChannelById(ability.ChannelId, true)
			if err != nil {
				return nil, err
			}
			channels = append(channels, ch)
		}
	}
	var original *Channel
	for _, ch := range channels {
		if ch.Id == selected {
			original = ch
			break
		}
	}
	if original == nil || original.Status != common.ChannelStatusEnabled {
		return nil, nil
	}
	peers, weightSum := []*Channel{}, 0
	for _, ch := range channels {
		if ch.Status != common.ChannelStatusEnabled || ch.GetPriority() != original.GetPriority() || ch.Type != original.Type || ch.GetModelMapping() != original.GetModelMapping() {
			continue
		}
		if ok, _ := ChannelSatisfiesFilters(ch, modelName, filters); ok {
			peers = append(peers, ch)
			weightSum += ch.GetWeight()
		}
	}
	result := []milvlgadmission.Candidate{}
	for _, ch := range peers {
		weight := ch.GetWeight()
		if !common.MemoryCacheEnabled {
			weight += 10 // Matches the native database routing path.
		} else if weightSum == 0 {
			weight = 1
		}
		if weight > 0 {
			candidate := milvlgadmission.Candidate{Channel: ch.Id, Weight: weight}
			if ch.Id == selected {
				result = append([]milvlgadmission.Candidate{candidate}, result...)
			} else {
				result = append(result, candidate)
			}
		}
	}
	return result, nil
}
