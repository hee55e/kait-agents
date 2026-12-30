package main

import (
	"bufio"
	"encoding/json"
	"errors"
	"html"
	"io"
	"net/http"
	"net/url"
	"os"
	"regexp"
	"strings"
	"time"
)

const (
	defaultTimeoutSeconds = 15.0
	maxTimeoutSeconds     = 120.0
	defaultMaxBytes       = 2 * 1024 * 1024
	maxAllowedMaxBytes    = 8 * 1024 * 1024
)

var (
	scriptStyleRe = regexp.MustCompile(`(?is)<(script|style|noscript)[^>]*>.*?</\1>`)
	tagRe         = regexp.MustCompile(`(?is)<[^>]+>`)
	wsRe          = regexp.MustCompile(`\s+`)
	titleRe       = regexp.MustCompile(`(?is)<title[^>]*>(.*?)</title>`)
)

type Request struct {
	URL            string  `json:"url"`
	TimeoutSeconds float64 `json:"timeout_seconds,omitempty"`
	MaxBytes       int     `json:"max_bytes,omitempty"`
}

type Response struct {
	Text     string         `json:"text,omitempty"`
	MimeHint string         `json:"mime_hint,omitempty"`
	Metadata map[string]any `json:"metadata,omitempty"`
	Error    string         `json:"error,omitempty"`
}

func main() {
	req, err := decodeRequest(os.Stdin)
	if err != nil {
		emit(Response{Error: err.Error()}, 1)
		return
	}

	targetURL := strings.TrimSpace(req.URL)
	if targetURL == "" {
		emit(Response{Error: "url is required"}, 1)
		return
	}
	if !isHTTPURL(targetURL) {
		emit(Response{Error: "unsupported url scheme"}, 1)
		return
	}

	timeoutSeconds := clampTimeout(req.TimeoutSeconds)
	maxBytes := clampMaxBytes(req.MaxBytes)

	text, title, err := fetchAndExtract(targetURL, timeoutSeconds, maxBytes)
	if err != nil {
		emit(Response{Error: err.Error()}, 1)
		return
	}
	if strings.TrimSpace(text) == "" {
		text = "(No content extracted)"
	}

	metadata := map[string]any{
		"source": targetURL,
		"engine": "go_web_parser",
	}
	if title != "" {
		metadata["title"] = title
	}

	emit(Response{
		Text:     text,
		MimeHint: "text/html",
		Metadata: metadata,
	}, 0)
}

func decodeRequest(r io.Reader) (Request, error) {
	scanner := bufio.NewScanner(io.LimitReader(r, 1024*1024))
	scanner.Buffer(make([]byte, 0, 4096), 1024*1024)
	if !scanner.Scan() {
		if err := scanner.Err(); err != nil {
			return Request{}, err
		}
		return Request{}, errors.New("empty request")
	}

	line := scanner.Text()
	var req Request
	if err := json.Unmarshal([]byte(line), &req); err != nil {
		return Request{}, err
	}
	return req, nil
}

func emit(resp Response, exitCode int) {
	encoder := json.NewEncoder(os.Stdout)
	encoder.SetEscapeHTML(false)
	_ = encoder.Encode(resp)
	os.Exit(exitCode)
}

func isHTTPURL(raw string) bool {
	parsed, err := url.Parse(raw)
	if err != nil {
		return false
	}
	if parsed == nil {
		return false
	}
	scheme := strings.ToLower(parsed.Scheme)
	return (scheme == "http" || scheme == "https") && parsed.Host != ""
}

func clampTimeout(v float64) float64 {
	if v <= 0 {
		return defaultTimeoutSeconds
	}
	if v > maxTimeoutSeconds {
		return maxTimeoutSeconds
	}
	return v
}

func clampMaxBytes(v int) int {
	if v <= 0 {
		return defaultMaxBytes
	}
	if v > maxAllowedMaxBytes {
		return maxAllowedMaxBytes
	}
	return v
}

func fetchAndExtract(targetURL string, timeoutSeconds float64, maxBytes int) (string, string, error) {
	client := &http.Client{Timeout: time.Duration(timeoutSeconds * float64(time.Second))}

	req, err := http.NewRequest(http.MethodGet, targetURL, nil)
	if err != nil {
		return "", "", err
	}
	req.Header.Set("User-Agent", "KAIT-GoWebParser/1.0")
	req.Header.Set("Accept-Language", "en-US,ko;q=0.8")

	resp, err := client.Do(req)
	if err != nil {
		return "", "", err
	}
	defer resp.Body.Close()

	if resp.StatusCode < 200 || resp.StatusCode >= 300 {
		return "", "", errors.New("unexpected status code")
	}

	limited := io.LimitReader(resp.Body, int64(maxBytes+1))
	body, err := io.ReadAll(limited)
	if err != nil {
		return "", "", err
	}
	if len(body) > maxBytes {
		return "", "", errors.New("response exceeded max_bytes")
	}

	raw := string(body)
	title := extractTitle(raw)
	text := extractVisibleText(raw)
	return text, title, nil
}

func extractTitle(raw string) string {
	matches := titleRe.FindStringSubmatch(raw)
	if len(matches) < 2 {
		return ""
	}
	return normalizeText(html.UnescapeString(matches[1]))
}

func extractVisibleText(raw string) string {
	withoutScript := scriptStyleRe.ReplaceAllString(raw, " ")
	withoutTags := tagRe.ReplaceAllString(withoutScript, " ")
	return normalizeText(html.UnescapeString(withoutTags))
}

func normalizeText(raw string) string {
	trimmed := strings.TrimSpace(raw)
	if trimmed == "" {
		return ""
	}
	compact := wsRe.ReplaceAllString(trimmed, " ")
	return strings.TrimSpace(compact)
}
