# frontend/src/components/attention

[中文说明](README_zh.md)

M-02 Dashboard attention cards. Mounted into `#dash-attention` by `features/attention/boot.ts` (injected above `.dash-grid`). Cards are real buttons — click builds navigation locally from the closed target set.

## Files

| File | Responsibility |
| --- | --- |
| [`AttentionCard.tsx`](AttentionCard.tsx) | One card: safe title, project/session, updated time, next-action hint. G-34: a decision card shows `.attn-step` ("Stuck at: … · waiting 9m") in place of the bare relative time. R1-UIC-5: a question the app itself asks shows an "OpenAI4S asks" badge (`.attn-app`) after the status word; a model's question never does. |
| [`AttentionStream.tsx`](AttentionStream.tsx) | Card list bound to the lane-local `attentionCards` signal. |
| [`attention.css`](attention.css) | Lane-local card chrome. Global tokens stay with F-21. |
| [`index.ts`](index.ts) | Re-exports `AttentionStream` / `AttentionCard`. |
