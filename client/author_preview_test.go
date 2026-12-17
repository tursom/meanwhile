package main

import (
	"io"
	"net/http"
	"strings"
	"testing"
)

func TestAuthorPreviewRejectsPartialResponses(t *testing.T) {
	const complete = `{"preview":{"status":"committed","revision":9007199254740993,"replayed":false,"deliveries":[],"view_data":{"t":"null"}},"approval":"ok"}`
	for _, response := range []string{
		`{"preview":{"status":"suspended","continuation":"private"},"approval":"unexpected"}`,
		strings.Replace(complete, "9007199254740993", "9007199254740992", 1),
		strings.Replace(complete, `"ok"`, `null`, 1),
		strings.Replace(complete, `false`, `true`, 1),
		complete,
	} {
		t.Run(response, func(t *testing.T) {
			serveRaw(t, func(w http.ResponseWriter, r *http.Request) { io.WriteString(w, response) })
			t.Setenv(authorToken, "author-secret")
			got := workspaceRun(t, response != complete, `{"expected_rev":9007199254740993}`, "--json", "--workspace", "w", "author-preview")
			if response == complete && got != complete || response != complete && !strings.Contains(got, "重新预演") {
				t.Fatal(got)
			}
		})
	}
}

func TestAuthorResumeAndInvalidApprovalNeverSend(t *testing.T) {
	serveRaw(t, func(http.ResponseWriter, *http.Request) { t.Error("unexpected request") })
	t.Setenv(authorToken, "author-secret")
	guideContains(t, workspaceRun(t, true, `{}`, "--workspace", "w", "author-resume"), "无法续算")
	for _, approval := range []string{`null`, `"  "`, `true`} {
		workspaceRun(t, true, `{"confirm":true,"approval":`+approval+`}`, "--workspace", "w", "author-apply")
	}
}
