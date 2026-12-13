# Demo policy snapshot (fictional; verify before real use)
```json
{
  "source_url": "https://example.invalid/policies/google-play",
  "captured_at": "2026-12-10",
  "topics": {
    "refund": {
      "steps": [
        "중복 결제는 고객센터에 문의"
      ],
      "required": [
        "결제일",
        "승인번호"
      ],
      "contact": "support@example.invalid"
    }
  }
}
```
