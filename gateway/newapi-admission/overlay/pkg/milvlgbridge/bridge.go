// Package milvlgbridge authenticates the website's internal metering boundary.
package milvlgbridge

import (
	"crypto/sha256"
	"crypto/subtle"
	"encoding/hex"
	"errors"
	"strconv"
	"strings"
	"sync"
)

var mu sync.RWMutex
var tokenHash string

func Configure(expected, next string, save func() error) error {
	if next != "" {
		decoded, err := hex.DecodeString(next)
		if err != nil || len(decoded) != sha256.Size {
			return errors.New("invalid metering token hash")
		}
	}
	mu.Lock()
	defer mu.Unlock()
	if tokenHash != expected {
		return errors.New("metering configuration changed")
	}
	if err := save(); err != nil {
		return err
	}
	tokenHash = next
	return nil
}

func Hash() string { mu.RLock(); defer mu.RUnlock(); return tokenHash }

func Trusted(token string) bool {
	if len(token) < 32 || len(token) > 256 {
		return false
	}
	sum := sha256.Sum256([]byte(token))
	mu.RLock()
	defer mu.RUnlock()
	return tokenHash != "" && subtle.ConstantTimeCompare([]byte(tokenHash), []byte(hex.EncodeToString(sum[:]))) == 1
}

func Trace(value string) bool {
	if !strings.HasPrefix(value, "mw_") || len(value) != 35 {
		return false
	}
	_, err := hex.DecodeString(value[3:])
	return err == nil
}

func Channels(value string) (map[int]bool, error) {
	if value == "" {
		return nil, nil
	}
	if len(value) > 60000 {
		return nil, errors.New("priced channel list too long")
	}
	result := map[int]bool{}
	for _, part := range strings.Split(value, ",") {
		id, err := strconv.Atoi(part)
		if err != nil || id < 1 || len(result) >= 10000 {
			return nil, errors.New("invalid priced channel")
		}
		result[id] = true
	}
	return result, nil
}
