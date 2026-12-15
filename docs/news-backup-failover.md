# SKYTICAL 跨主機新聞備援與 `skytical.tech` 主備切換手冊

本文件說明如何將 PR #693 的外部備援（Muse／dot）與 Altare U3 + KV + Edge Functions 接上正式網域 **`skytical.tech`**，讓 GitHub Actions／Pages 失效時，外部備援仍可持續更新並服務正式站。

> **目前狀態**：測試站 [skytical-staging.go.altare.global](https://skytical-staging.go.altare.global) 已完成實機發布與回讀核對；正式網域 `skytical.tech` 目前仍指向 GitHub Pages（`185.199.108-111.153`，NS 位於 `orderbox-dns.com`），尚未執行 DNS 切換。

## 1. 角色與時段防重契約

- **GitHub Actions（主排程）**：每小時 `:45` UTC 啟動，透過共用 Git 鎖（`pipeline/news_run_lock.py`）搶佔該小時時段並發布至 GitHub Pages。
- **Muse（第一備援）**：每小時 `:50` UTC（寬限 5 分鐘）檢查共用開關與時段鎖；僅在 GitHub 未接手該時段時啟動製稿與發布。
- **dot（第二備援）**：每小時 `:55` UTC（寬限 10 分鐘）檢查共用開關與時段鎖；僅在 GitHub 與 Muse 皆未接手時啟動。
- **共用啟用開關**：Git ref `refs/heads/automation/news-backup-enabled` 存在且主機環境變數 `AVWIRE_NEWS_BACKUP_ENABLED=true` 同時成立時，外部備援才會運作。

## 2. Muse 與 dot 外部排程設定

在 Muse 與 dot 主機各自建立乾淨的 SKYTICAL repo checkout、獨立持久化產物目錄（例如 `/var/lib/skytical-backup/artifacts`），並安裝兩個可執行包裝腳本（呼叫專案 `.venv/bin/python`）：

1. **製稿端包裝腳本**（例如 `/usr/local/bin/skytical-backup-produce`，`chmod +x`）：
   ```sh
   #!/usr/bin/env sh
   set -eu
   exec /path/to/SKYTICAL/.venv/bin/python \
     /path/to/SKYTICAL/pipeline/news_backup_producer.py \
     "$1" "$2" --root /path/to/SKYTICAL
   ```
2. **發布端包裝腳本**（例如 `/usr/local/bin/skytical-backup-publish`，`chmod +x`）：
   ```sh
   #!/usr/bin/env sh
   set -eu
   exec /path/to/SKYTICAL/.venv/bin/python \
     /path/to/SKYTICAL/pipeline/news_backup_altare_publisher.py \
     "$1" "$2" "$3"
   ```

必要環境變數（放於主機私密 env 檔，權限 `0600`，**不可提交進 Git**）：

- `AVWIRE_NEWS_BACKUP_ENABLED=true`
- `AVWIRE_PAID_BUDGET_ENABLED=true`、`GH_TOKEN`（與主站共用 `paid-budget.json` 帳本及資料推送）
- 模型金鑰（與主站相同：`GEMINI_API_KEY`、`NVIDIA_API_KEY`、`GROQ_API_KEY`、`OPENROUTER_API_KEY`、`CLOUDFLARE_API_TOKEN`、`CLOUDFLARE_ACCOUNT_ID`、`OPENAI_API_KEY`）
- `SKYTICAL_ALTARE_PUBLISH_URL`（上傳端 Edge Function 網址）
- `SKYTICAL_ALTARE_PUBLISH_TOKEN`（32 字元以上私密 Bearer Token）
- `SKYTICAL_NEWS_BACKUP_READBACK_URL`（正式站設 `https://skytical.tech`，測試站設 `https://skytical-staging.go.altare.global`）

排程範例（UTC cron）：

```cron
# Muse（每小時 :50 UTC）
50 * * * * . /etc/skytical-backup.env && /path/to/SKYTICAL/.venv/bin/python /path/to/SKYTICAL/pipeline/news_backup_runner.py muse --root /path/to/SKYTICAL --artifacts /var/lib/skytical-backup/artifacts --producer /usr/local/bin/skytical-backup-produce --publisher /usr/local/bin/skytical-backup-publish

# dot（每小時 :55 UTC）
55 * * * * . /etc/skytical-backup.env && /path/to/SKYTICAL/.venv/bin/python /path/to/SKYTICAL/pipeline/news_backup_runner.py dot --root /path/to/SKYTICAL --artifacts /var/lib/skytical-backup/artifacts --producer /usr/local/bin/skytical-backup-produce --publisher /usr/local/bin/skytical-backup-publish
```

## 3. Altare 正式站建立與 `skytical.tech` DNS 切換

> 以下步驟影響正式網域，須由網域管理員確認後再執行。

1. **建立正式備援資源（與測試站隔離）**：
   - 建立正式 KV（例如 `skytical-prod-state`）與私有 U3 桶（例如 `skytical-prod-backup`）。
   - 部署唯讀靜態站 Edge Function（`pipeline/altare_edge_worker/index.ts`，綁定唯讀 `SITE_STATE`、`SITE_FILES`），其中 `www.skytical.tech` 會自動 301 導向 `https://skytical.tech`。
   - 部署獨立認證上傳端 Edge Function（`pipeline/altare_edge_worker/uploader.ts`，綁定讀寫 `SITE_STATE`、`SITE_FILES` 與私密變數 `PUBLISH_TOKEN`）。
2. **先預熱正式發布內容**：
   - 用 `news_backup_altare_publisher.py` 推上最新一版不含 `noindex` 的正式站 ZIP，確認預設 `*.go.altare.global` 網址通過 `news_backup_readback.py`。
3. **綁定正式網域 `skytical.tech` 與 `www.skytical.tech`**：
   - 執行 `altr functions domains add <prod-function> skytical.tech` 與 `altr functions domains add <prod-function> www.skytical.tech`，取得 Altare 指派的 CNAME／驗證目標。
4. **DNS 主備切換（二選一）**：
   - **方案 A（託管至 Altare DNS，方便單一指令切換）**：先執行 `altr dns add skytical.tech` 匯入現有紀錄，在網域註冊商（目前為 `orderbox-dns.com`）將 NS 指向 Altare；平常維持指向 GitHub Pages（`185.199.108-111.153`），GitHub Pages 故障時以 `altr dns records` 切換至 Altare Edge Function，恢復後切回。
   - **方案 B（維持原註冊商 DNS）**：保留 `orderbox-dns.com`，故障時直接於註冊商後台將 `skytical.tech`（ALIAS／ANAME）與 `www.skytical.tech`（CNAME）改指 Altare Edge Function 目標。
5. **啟用與停用外部備援**：
   - 啟用：在遠端建立 `refs/heads/automation/news-backup-enabled`。
   - 緊急停用：刪除遠端 `refs/heads/automation/news-backup-enabled`（不需登入各台備援機即可立即停止所有新時段接手）。

## 4. GitHub 完全中斷時的 Altare outage writer

`altare` 是獨立的主機端 outage writer，每 5 分鐘執行一次 runner。一般情況下，Muse 與 dot 流程不變；只有設為 `SKYTICAL_OUTAGE_WRITER=true` 的主機可在 GitHub 完全不可達時接手。runner 會先驗證本機 `origin` 指向正式 SKYTICAL repository，再以 Git 查詢 `origin/main`。Git 查詢失敗時會探測 GitHub API：若 API 仍回應 5xx 以下的狀態，代表服務只有部分故障，runner 會拒絕 outage mode；API 連線失敗、逾時或回應 5xx 才視為 GitHub 不可達。Altare 主機沒有 GitHub 寫入憑證，任何情況都不會 push，也不會在 GitHub 可達時進入線上製稿或發布路徑。

- 啟用 Altare 接手前，請在 `skytical-prod-state` KV namespace 設定 `news-backup-enabled` 為 `true`。主機也必須設定 `AVWIRE_NEWS_BACKUP_ENABLED=true`、`SKYTICAL_OUTAGE_WRITER=true`，以及 `SKYTICAL_ALTARE_PUBLISH_URL` 和 `SKYTICAL_ALTARE_PUBLISH_TOKEN`。缺少 KV 開關時，主機不會製稿。
- `altare` 有 25 分鐘寬限期，讓 GitHub 與原有備援角色先接手。備援發布端會檢查 `/current`，避免覆蓋已發布的時段。outage writer 使用 `artifacts/outage-state.json` 的本機 `flock` 租約；它不是跨主機鎖，**全系統只能有一台主機設定 `SKYTICAL_OUTAGE_WRITER=true`**。
- GitHub 完全不可達時，outage mode 不執行 Git pull、鎖續租、GitHub paid-budget 同步、資料 replay 或 push。資料會在本機更新並提交，`data/paid-budget.json` 的本機帳本繼續限制付費額度。發布失敗後重試只會重送已記錄的 ZIP digest，不會重跑模型。
- GitHub 可達時，Altare 只執行 `git fetch origin main` 與 checkout 同步，不會呼叫 `GitRefRunLock`、producer 或 publisher。若本機沒有領先提交，僅在工作目錄乾淨時 fast-forward；若有 outage 提交，主機會查詢 `outage/bundle-ack`。收到符合本機 HEAD 且已合併至 `origin/main` 的 ack 後，才會把 checkout 重設至 `origin/main`；否則把 `origin/main..HEAD` 打包並透過 Altare 上傳，等待 GitHub Actions 復原。主機不需要也不得持有 GitHub 寫入憑證。
- GitHub Actions 的 hourly update job 會在新聞管線前檢查 `outage/bundle-meta` 與 ack；有待處理 bundle 時，下載並驗證 SHA-256 和 Git bundle，切到臨時分支，再使用既有 `_push_data_with_retry` rebase 至 `origin/main`、執行 `data_merge` guard 並重試 push。成功後才寫入 `outage/bundle-ack`，其中記錄 bundle HEAD 與已推送的 main SHA。Altare 暫時無法連線時，hourly job 只記錄警告並繼續；資料衝突或 bundle 驗證失敗則停止該次 job，且不寫 ack。這些 bundle、metadata 與 ack 存在 `skytical-prod-state` KV 的 `outage/bundle`、`outage/bundle-meta`、`outage/bundle-ack` keys。
- DNS 切回 GitHub Pages 前也會 fetch，並確認 `origin/main..HEAD` 的提交數為零；這會在 GitHub Actions 回復 backlog 並由 Altare 收到 ack 後成立。

### 安裝 outage writer 與密封環境

在 Altare Linux 主機的 SKYTICAL checkout 執行 `sudo scripts/news-backup-host/install.sh`。安裝程式會準備系統依賴、`.venv`、持久化 artifact 目錄與 X25519 主機金鑰。檢查 `/etc/skytical-backup/config`，填入發布 URL、bootstrap Bearer token 與 `altr` 執行檔位置；設定檔維持 root 所有、僅 root 與 backup 群組可讀，主機私鑰 `/var/lib/skytical-backup/host.key` 則由 backup 使用者保管。不要把主機私鑰或解密後的環境檔提交到 Git。

將 `/var/lib/skytical-backup/host.pub` 安全地放入 repo 的 `config/news-backup-host-key.pub`，再執行 GitHub Actions 的 **Refresh news backup host environment** workflow。它每週及手動觸發時會以該公鑰加密新聞與建站所需的環境變數，透過已認證的 uploader 寫入 `sealed/backup-env`；不會密封 `GH_TOKEN`，因為 Altare 主機不持有 GitHub 寫入憑證。若 repo 尚無公鑰，workflow 會略過。主機每輪檢查 `/var/lib/skytical-backup/backup.env` 的年齡，超過 24 小時就向 uploader 取回密文，解密後以 `0600` 原子寫入。這些執行期檔案位於 backup 使用者擁有的 `/var/lib/skytical-backup`；不要把主機私鑰或解密後的環境檔提交到 Git，也不要把模型金鑰放入程式碼或 workflow 輸出。

安裝後確認 `/etc/skytical-backup/config` 中的路徑與發布端設定正確，再以 `nohup scripts/news-backup-host/loop.sh >/dev/null 2>&1 &` 或 tmux 長期執行 loop。迴圈會呼叫 `altare` runner、DNS failover 與各自的日誌。`scripts/news-backup-host/produce` 和 `publish` 是載入密封環境後呼叫 `.venv/bin/python` 的包裝程式。

### DNS 自動切換

`pipeline/news_backup_dns_failover.py` 依 `config/news-backup-dns.json` 管理 `@` 與 `www` 的 A、AAAA、CNAME 記錄。它以 `curl --resolve` 分別探測兩個 GitHub Pages IP，並確認 Altare 根網址的發布標頭。兩個 Pages 探測都失敗且 Altare 健康連續 3 次後，才會切換至 Altare；兩個 Pages 探測連續健康 6 次，且 fetch 後沒有 outage backlog，才切回 GitHub Pages。TXT 與其他非管理記錄不會刪除。

正式 DNS 尚未確認 apex CNAME 支援與 Altare custom domain 狀態前，不要讓主機自動執行實際切換。可先用 `--dry-run` 檢視計畫；dry-run 不會執行 `altr dns records rm` 或 `add`。目前文件描述的是操作設計，不代表正式 DNS 已切換。
