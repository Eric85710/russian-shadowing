# 俄文跟讀 Russian Shadowing

讓 AI 寫分級俄文故事和長文，合成語音後在瀏覽器裡跟讀。介面與翻譯是繁體中文。

*Self-hosted Russian shadowing practice for Traditional Chinese speakers: AI-written graded texts, TTS audio,
word-by-word highlighting. Source-available for noncommercial use.*

## 功能
- A0–A2 分級短故事，B1–C1 長文；時事分析與技術文章會上網搜尋並附來源
- 逐句合成語音，念到哪個單字就亮哪個字
- 跟讀停頓、單句循環、AB 循環、語速調整、重音標示、點單字查 Wiktionary
- 故事庫、每日排程、用量紀錄、手機版面、深淺色與六種主題色

## 快速開始
需要 Docker 與 Docker Compose（Linux）。

    git clone https://github.com/Eric85710/russian-shadowing.git && cd russian-shadowing
    cp .env.example .env && chmod 600 .env    # 選一個 AI，填入它的金鑰
    ./set-password.sh                         # 設定管理密碼（產文、刪除、排程用）
    docker compose up -d --build

開 http://localhost:8765 。服務只綁本機；遠端可用 `ssh -L 8765:127.0.0.1:8765 帳號@伺服器`，
要掛網域請在前面放有 HTTPS 的反向代理。

容器以 UID 1000 執行，`library/` 和 `data/` 要讓它可寫入。

## 選擇 AI
在 `.env` 設定 `AI_PROVIDER` 與 `AI_CLI`（建置時安裝哪個指令列工具）。

| AI_PROVIDER | AI_CLI | 認證 | 時事／技術文章 | 測試狀態 |
|---|---|---|---|---|
| `claude` | `claude` | `./set-token.sh`（訂閱）或 `ANTHROPIC_API_KEY` | 支援 | 實際使用中 |
| `codex` | `codex` | `CODEX_API_KEY` | 支援 | 只用假的 CLI 測過 |
| `antigravity` | `antigravity` | `GEMINI_API_KEY` | 不支援 | 只用假的 CLI 測過 |
| `openai` | `none` | `OPENAI_BASE_URL`、`LLM_MODEL`、`OPENAI_API_KEY`（可省） | 不支援 | 只用假的 API 測過 |

開源模型走 `openai`：Ollama、LM Studio、vLLM、llama.cpp server 都提供相容端點。主機上的 Ollama 用
`http://host.docker.internal:11434/v1`（Ollama 需設定 `OLLAMA_HOST=0.0.0.0` 容器才連得到，並用防火牆擋外部）。
小模型的俄文和重音常常出錯，建議用大一點的模型並抽查。

手動產一篇：`docker compose run --rm gen generate --level A1 --topic food`
匯入自己寫的故事：`docker compose run --rm gen import inbox/001-moy-kot.json`

## 安全
- 預設需要密碼才能產文、刪除、改排程；瀏覽和播放不用密碼。`OPEN_ACCESS=1` 會取消密碼，
  任何人都能用你的 AI 額度，不建議公開網站使用。
- 主題文字會送進 AI。`codex` 和 `antigravity` 是有工具能力的代理程式，可能被惡意主題誘導去讀容器裡的檔案
  或環境變數（包括它自己的金鑰）。這兩種請務必保留密碼，不要開 `OPEN_ACCESS`。
- 網頁容器拿不到任何 AI 金鑰；產文在沒有對外連接埠的 worker 容器裡執行。

## 注意事項
- 語音用 [edge-tts](https://github.com/rany2/edge-tts)，它呼叫的是 Microsoft Edge 的朗讀服務，非正式 API，隨時可能失效。
- AI 寫的俄文、重音、翻譯和事實都可能有錯；時事文章請以原始來源為準。
- 用訂閱帳號的 CLI 時，請自行遵守該服務的使用條款。

## 開發
    python3 -m unittest discover tests

## 授權
[PolyForm Noncommercial 1.0.0](LICENSE)：可自由使用、修改、散布，但**不得用於商業用途**。
因為限制商用，它屬於「原始碼公開」，不是 OSI 定義的開源授權。
