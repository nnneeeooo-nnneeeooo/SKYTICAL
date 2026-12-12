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
