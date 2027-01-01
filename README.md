# 俄文／英文跟讀 Russian & English Shadowing

讓 AI 寫分級俄文或英文故事和長文，合成語音後在瀏覽器裡跟讀。介面與翻譯是繁體中文。

*Self-hosted Russian and English shadowing practice for Traditional Chinese speakers: AI-written graded texts, TTS audio,
word-by-word highlighting. Source-available for noncommercial use.*

![俄文跟讀的故事頁：目前句子、播放控制與全文](docs/screenshot.webp)

## 功能
- 學俄文或英文：點左上角的標題切換，故事庫和產生故事會跟著換語言
- A0–A2 分級短故事，B1–C1 長文；時事分析與技術文章會上網搜尋並附來源
- 逐句合成語音，念到哪個單字就亮哪個字，對應的中文詞一起亮，單字下方顯示它在這句的意思
- 跟讀停頓、單句循環、AB 循環、語速調整、重音標示（俄文）、KK 或 IPA 音標（英文）、點單字單獨重念，並看意思、原形和文法（俄文可再查 Wiktionary，英文查劍橋詞典）
- 跟讀句數、故事和生字依語言分開統計，用量頁點一個語言就只看它的圖表
- 生字本：點單字後按「收藏」，連同意思和原句存進帳號；可以複習（記得的隔 1 到 60 天再出現），也能回到原句重聽
- 往下捲動時出現迷你播放器（電腦版）
- 單篇分享連結，用量頁列出分享中的文章
- 產生進度條：寫文章、合成語音（第幾句／共幾句）、整理音檔
- 家人帳號：登入／註冊頁與邀請連結，各人的跟讀紀錄和偏好分開、跨裝置同步（SQLite）
- 每日自動備份、容器健康檢查
- 故事庫、每日排程、用量紀錄、手機版面、深淺色與六種主題色

## 快速開始
需要 Docker 與 Docker Compose（Linux）。

    git clone https://github.com/Eric85710/russian-shadowing.git && cd russian-shadowing
    cp .env.example .env && chmod 600 .env    # 選一個 AI，填入它的金鑰
    docker compose up -d --build
    docker compose exec web python userdb.py invite   # 印出邀請碼

開 http://localhost:8765 。服務只綁本機；遠端可用 `ssh -L 8765:127.0.0.1:8765 帳號@伺服器`，
要掛網域請在前面放有 HTTPS 的反向代理。

接著按網頁右上角「登入」→「註冊」，填邀請碼、名稱和密碼。**第一個註冊的人是管理員。**

容器以 UID 1000 執行，`library/`、`data/`、`userdata/`、`backups/` 要讓它可寫入。
`docker compose ps` 會顯示每個容器是否正常（healthy）。

## 帳號
- 管理員在帳號頁產生邀請連結（7 天內有效、用一次），家人打開就能註冊。沒有開放註冊。
- 成員可以產生故事；刪除、排程、邀請和移除帳號只有管理員能做。瀏覽和播放不用登入。
- 故事庫和每日產文額度全家共用。
- 也能在終端機管理：`./add-user.sh 名稱 --admin` 建立帳號，`./add-user.sh --passwd 名稱` 重設忘記的密碼。
- 資料在 `userdata/users.db`，只掛給網頁和備份容器。密碼以 scrypt 雜湊儲存；
  登入權杖和邀請碼只存雜湊。十分鐘內同一來源錯 5 次、或同一帳號錯 20 次就先擋下。每天會自動備份（見「備份」）。

### 從舊版升級
以前的單一管理密碼（`admin.env`、`set-password.sh`）已移除。`git pull` 後執行 `docker compose up -d --build`，
再照「快速開始」的步驟建立管理員；`admin.env` 可以刪掉。

## 備份
`backup` 容器每天備份一次到 `backups/`，不需要設定 cron：
- `daily/日期/`：帳號資料庫和故事清單，保留最近 14 天。
- `library/`：每篇故事的檔案，只複製新的；在網頁刪掉的故事這裡仍會保留。

立刻備份：`docker compose exec backup python backup.py --now`。
備份和原始資料在同一顆硬碟，硬碟壞掉會一起不見，請另外把 `backups/` 複製到別台機器。裡面有密碼雜湊，不要公開。

還原（把日期換成要用的那天）：

    docker compose down
    rm -f userdata/users.db-wal userdata/users.db-shm
    cp backups/daily/2026-01-01/users.db userdata/users.db
    cp -r backups/library/. library/ && cp backups/daily/2026-01-01/index.json library/index.json
    docker compose up -d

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
英文加上 `--lang en`：`docker compose run --rm gen generate --lang en --level A1 --topic food`
匯入自己寫的故事：`docker compose run --rm gen import inbox/001-moy-kot.json`（英文故事把句子的 `ru` 欄位改成 `en`）

### 幫舊故事補逐字中文和音標
新產生的故事會自動標好。之前的故事和自己匯入的故事用這個指令補，不會重新合成語音：

    docker compose run --rm gen gloss              # 全部補
    docker compose run --rm gen gloss --limit 2    # 先補兩篇

短故事每篇呼叫一次 AI，長文每 12 句一次；不算進每日產文額度，但會用到 AI 本身的用量。
還沒有音標的英文故事也會重新標一次。已經標好的會略過，中斷後重跑會接著做。沒標成的句子照舊只顯示整句中文。

## 安全
- 預設要登入才能產文。`OPEN_ACCESS=1` 會讓未登入的訪客也能產文、刪除、改排程，不建議公開網站使用。
- 主題文字會送進 AI。`codex` 和 `antigravity` 是有工具能力的代理程式，可能被惡意主題誘導去讀容器裡的檔案
  或環境變數（包括它自己的金鑰）。這兩種不要開 `OPEN_ACCESS`，邀請碼也只給信任的人。
- 反向代理要用真正的來源位址覆寫 `X-Real-IP`（Nginx：`proxy_set_header X-Real-IP $remote_addr;`），登入錯誤次數才會照來源分開算。
- 經由 HTTPS 反向代理時會送出 HSTS，瀏覽器之後半年只用 HTTPS 連這個網域。代理要設定 `X-Forwarded-Proto`。
- 所有容器都以一般使用者執行，並移除 Linux 特權（`cap_drop`、`no-new-privileges`）。
- 網頁容器拿不到任何 AI 金鑰；產文在沒有對外連接埠的 worker 容器裡執行。

## 注意事項
- 語音用 [edge-tts](https://github.com/rany2/edge-tts)，它呼叫的是 Microsoft Edge 的朗讀服務，非正式 API，隨時可能失效。
- AI 寫的俄文和英文、重音、音標、翻譯、逐字對應、文法說明和事實都可能有錯；時事文章請以原始來源為準。
- 用訂閱帳號的 CLI 時，請自行遵守該服務的使用條款。

## 開發
    python3 -m unittest discover tests    # 有裝 Node.js 時會一併測試網頁程式

## 授權
[PolyForm Noncommercial 1.0.0](LICENSE)：可自由使用、修改、散布，但**不得用於商業用途**。
因為限制商用，它屬於「原始碼公開」，不是 OSI 定義的開源授權。
