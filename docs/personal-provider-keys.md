# Personal provider keys

In Buddy, open **Settings → Personal provider keys** after signing in. Enter a
Deepgram, Cohere, or Anthropic Claude API key and choose **Save key** for that
provider. The status becomes **Personal key saved**. Save another key to replace
it; **Remove key** restores Buddy managed access. Refresh provider access reloads
status. Saved keys are never displayed or returned. Jev remains separately
configurable under **Presentation decisions**, using the operating-system vault.

These three keys belong to the signed-in Buddy account, including on another
installation connected to the same backend. They are submitted over HTTPS and
stored as KMS ciphertext in PostgreSQL. The desktop does not persist them.
They are decrypted only by the API/worker for an operation using the stored owner
identity; neither queue messages nor analysis records contain plaintext keys.
The KMS encryption context binds purpose, owner UUID, and provider. Runtime IAM
allows API encrypt/decrypt and worker decrypt for that purpose only. The migration
role creates `provider_credentials`; normal readiness requires the new table.
Apply the Terraform personal-provider-key role policies before using this feature.
Configuration uses the existing `BUDDY_DATA_KMS_KEY_ARN` and `BUDDY_AWS_REGION`;
`BUDDY_PERSONAL_KEYS_ENABLED=false` disables management and personal selection.
Do not disable it while personal credentials remain configured: doing so deliberately
returns all operations to managed access. Tests leave it disabled unless opted in.

## What changes and what stays the same

- Deepgram uses the selected key when the next microphone stream starts. The EU
  WebSocket endpoint, language, audio encoding, and transcript handling stay the same.
  Replacing a key does not interrupt an existing stream.
- Cohere uses the selected key for search query rewriting, answers, embeddings and
  the supported legacy Cohere selector. Models, request bodies, retrieval contracts
  and limits stay the same. Current Jev decisions do not perform an extra key lookup.
- Claude uses the selected **Anthropic API key** for analysis and Visual QA for
  both PDF and PowerPoint, including queued analysis, server PDF QA and desktop
  PowerPoint preflight judging/corrections. Personal calls go to
  `https://api.anthropic.com/v1/messages`; managed calls stay on AWS Bedrock.
  Model, prompts, images/PDF input, output schemas, tools, generation parameters,
  parsing, grounding and correction rules are preserved. Anthropic's own account,
  regional availability and data policies apply to personal requests; this endpoint
  is not the Bedrock EU endpoint. AWS access keys are not Anthropic API keys.

Key selection is operation-local, never a mutation of the shared provider client.
Replacement/removal affects subsequent operations; an in-flight operation retains
its captured selection. A missing key means managed access. A selected key that
cannot be decrypted, is invalid, is rate-limited or fails never triggers a retry
with Buddy's managed credential. Existing finite provider errors remain errors.
Normal provider nondeterminism still applies; identical prompts do not guarantee
identical generated suggestions. Existing saved analysis is reused normally;
changing a key does not regenerate or revalidate it.

Usage/call counts remain observable. Calls with personal credentials have
`CredentialMode=personal` and zero `CostMicroUsd`, so Buddy's estimated managed
provider spend does not include another account's usage. Personal-provider billing
is handled by that provider. No credential content is emitted in metrics.

## Manual verification

1. With managed access, upload a small PDF and a small PPTX, review suggestions,
   run Visual QA and present each. Confirm speech, navigation and search work.
2. Save your own keys in Settings, one provider at a time. Leave Jev unchanged.
   Confirm each provider's status; restart the microphone after changing Deepgram.
3. Upload fresh copies of both formats. Confirm analysis, saved review, validation,
   automatic PDF QA and PowerPoint desktop QA/corrections use the same controls
   and action behavior as managed access. Present both; speak and use web search.
4. Replace each personal key with another valid key and retry a new operation.
   Remove each key and confirm its status returns to managed, then repeat.
5. An invalid key must produce a provider error without silently charging managed
   access. Restore a valid key or remove it. Sign out: fields must clear and key
   management must disable. Another account must not see your configured status.

Automated tests use synthetic credentials and controlled provider transports, plus
real disposable PostgreSQL migrations/CRUD. Live calls require authorized personal
keys and incur their provider charges; no real keys belong in test fixtures or logs.
