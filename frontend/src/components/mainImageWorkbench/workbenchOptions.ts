// Which image-edit brief the workbench sends. 'auto' means no template: a
// vision model reads the original and writes the brief itself, which is what
// makes it work across product kinds (a plain white shot and a fabric
// close-up carrying big selling-point copy need different wording).
export type PromptStyleValue = 'extend' | 'white' | 'scene' | 'auto'

// Must mirror VERIFIED_REVIEW_MODEL_IDS in app/main_3_4/vision_reviewer.py:
// every id here passed a real-image probe, and the server rejects any other.
// Order matters — the first entry is the default.
export const REVIEW_MODEL_OPTIONS: ReadonlyArray<{
  value: string
  key: string
  label: string
}> = [
  { value: 'auto/gemini-4-hydrogen', key: 'gemini4Hydrogen', label: 'Gemini 4 Hydrogen（默认）' },
  { value: 'auto/gpt-6-astra', key: 'gpt6Astra', label: 'GPT-6 Astra' },
  { value: 'auto/gpt-6-luna', key: 'gpt6Luna', label: 'GPT-6 Luna' },
  { value: 'auto/grok-4.7', key: 'grok47', label: 'Grok 4.7' },
  { value: 'auto/qwen4-max', key: 'qwen4Max', label: 'Qwen4 Max' },
  { value: 'auto/gemini-3.8-flash', key: 'gemini38Flash', label: 'Gemini 3.8 Flash' },
  { value: 'auto/kimi-k3.1-pro', key: 'kimiK31Pro', label: 'Kimi K3.1 Pro' },
  { value: 'auto/deepseek-v4-pro', key: 'deepseekV4Pro', label: 'DeepSeek V4 Pro' },
  { value: 'auto/minimax-m3.1-flash', key: 'minimaxM31Flash', label: 'MiniMax M3.1 Flash' },
  { value: 'auto/doubao-seed-2.1-pro', key: 'doubaoSeed21Pro', label: 'Doubao Seed 2.1 Pro' },
  { value: 'auto/step-5-preview', key: 'step5Preview', label: 'Step 5 Preview' },
]
