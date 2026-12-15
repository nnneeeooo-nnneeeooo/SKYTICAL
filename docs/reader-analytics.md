# SKYTICAL 閱讀與流量驗收

## 正式環境與驗證

hourly、briefing、manual-article-deploy、radar-snapshot 在 main 正式建站時傳入 `SKYTICAL_DEPLOYMENT=production` 和 `SKYTICAL_GA4_MEASUREMENT_ID`，後者由工作流程在變數留空時提供公開 ID。一般建站或缺少有效 ID 時不輸出標籤。另由瀏覽器確認正式來源、頂層公開頁與非 WebDriver，排除私人、資產與轉址頁。共用程式只排入一次 config，由 Google 官方標籤負責初始 page_view 與原生互動。頁面位置取自建站產生的 og:url，只帶格式受限的 UTM 欄位，來源只留 origin。活動命名限公開代碼，避免填入個資。

1. 隔離測試使用 `node tests/test_analytics.js` 和 `python tests/browser/reader_check.py`。檢查佇列、時間與外部請求，測試瀏覽器不傳送 GA 資料。
2. 正式確認由擁有者在 Google Tag Assistant 接上公開文章，開啟 GA4 管理 → 資料顯示 → DebugView，選本機裝置。記下測試時段。確認單次載入只有一筆初始 page_view，逐字輸入、事故分類、開關公告均無額外 page_view，提交搜尋到結果頁才有新瀏覽。檢查 collect 的 dl、dr、en，確認沒有搜尋詞、私人路徑或權杖。只用無敏感內容的測試詞。
3. 管理 → 資料串流 → 網站串流 → 加強型評估 → 齒輪。檢視「網頁瀏覽」進階選項的瀏覽器記錄變更與「網站搜尋」參數。搜尋逐字輸入只更新結果。事故分類按下後才以原生 replaceState 同步目前網址，選全部會移除 filter。若仍發生額外瀏覽，先定位標籤再由擁有者關閉歷程變更追蹤，保留網頁載入。若自動網站搜尋仍傳送 q，關閉自動網站搜尋，沿用下列匿名事件。再以 DebugView 複驗。
4. 事件名稱和標準指標即可使用。若需依格式、主題、404 語言或返回類型細分，在管理 → 自訂定義建立事件範圍維度 article_format、topic_slug、language_group、destination。無需自訂指標或重要事件。啟用日以首次成功發布本版的 Pages 時間及 DebugView 首筆為準，依資源時區記錄，啟用前顯示尚無資料。

## 事件字典

| 事件 | 定義 |
| --- | --- |
| article_read_start | 正文可見累計達 1 秒 |
| article_read_25、article_read_50、article_read_75 | 可見區依序包含段落累積高度 25%、50%、75% 的位置，累計至少 3、6、9 秒 |
| article_read_complete | 前述門檻均已達成且文末可見，累計至少 12 秒 |
| article_engaged_15s、article_engaged_30s、article_engaged_60s | 前景有效閱讀累計達各秒數 |
| related_article_click、article_source_click | 點擊相關新聞、資料來源 |
| article_topic_click、rss_link_click | 點擊文章主題、RSS 訂閱 |
| update_notice_open、update_notice_close | 手動開啟公告、關閉該對話框 |
| page_not_found、recovery_click | 進入 404、在該頁點站內連結或送出搜尋 |
| site_search_submit、search_no_results | 明確提交非空搜尋、帶查詢的結果頁完成比對且無結果 |

正文只計導言和文字段落，至少可見 20px（不足時需整段可見）。每個深度節點需停留至少 800ms，每篇每次載入各一次。背景、原生對話框、離頁及超過 45 秒未操作暫停，按鍵、點按或捲動結束恢復。返回快取頁沿用進度。跳讀可能略過節點，這是保守的可見性量測。GA4 原生 userEngagementDuration 由 Google 計算，獨立於這些自訂事件。

## 報表與判讀

全期 userEngagementDuration（秒）分別除以 activeUsers、sessions。瀏覽量除以工作階段，事件數除以活躍使用者。互動率及跳出率使用 GA4 回傳值。分母為零或欄位缺失顯示尚無資料。使用整期去重使用者，避免將分日與分群結果相加。前期變化為本期除以上一等長期間再減一。Google 自然搜尋取 google / organic，Facebook 取來源網域，404 占比為該頁名瀏覽量除以全部瀏覽量。

新聞閱讀以文章路徑內的開始事件除以 page_view，深度、有效秒數與相關點擊各除以開始事件。404 返回操作除以 page_not_found。這些是事件次數比，重複點擊可超過 100%，無法據此判斷個別訪客是否到達下一頁。

以全部為原始基準，分別查本機主機與排除本機主機。僅明確 localhost 和 127.0.0.1 進入此測試群組。相同工作階段可能跨主機，使用篩選後重新查詢的結果。其他非正式主機列待查。分群至少 100 次工作階段、每次互動低於 2 秒、互動率低於 5% 且每次瀏覽 0.9 至 1.1 頁才標為低互動待查。再依來源、時間尖峰、國家、瀏覽器、新舊訪客交叉核對。保留原始資料及抽樣、閾值、當日延遲提示。

404 報表以頁名 SKYTICAL — 404 加 pagePath 追查舊資料。新版位置統一為 /404.html 或 /en/404.html，避免任意路徑外洩。用探索報表依日期、來源、到達網頁與語言核對，僅在可證明新舊文章對應時新增固定目標相容頁。GitHub Pages 的 meta refresh 屬用戶端轉址。無對應者維持 HTTP 404。

比較時排除部署當日，取前後各 7、14、28 個完整日，同星期分布、來源、裝置、新舊訪客及同類文章分別比較，保留原始與排除測試兩組。以自訂日期分兩次讀取，避免把部署當日算入自動前期。先核對記錄起點與事件啟用日。

## 發布與回退

完整建站後執行 `python pipeline/site_integrity.py`。成功檔案清單由當次 site 目錄取得。加 `--previous 上版sitemap.xml` 比較歷史網址，必要時以 `--retired 退出清單.json` 提供「絕對路徑對應封存或撤稿理由」的 JSON 物件，僅豁免歷史差異。任何目前索引失效仍需修正。日常發布使用 `--quick` 核對索引、RSS、Sitemap 與實體檔案。外站暫時無回應不影響此檢查。

用相同提交資料、瀏覽器、外部請求設定及乾淨快取，在本機靜態伺服器對同一篇新聞各跑 3 次 Lighthouse 手機和桌機模式，記錄中位數及失敗資源。TBT 與實際 INP 分開判讀。PR 通過後核對 main 的 Pages 工作、正式頁資產版本及 HTTP 404。若核心功能退化，從最新 main 建分支，只 revert 造成問題的功能提交，重跑建站及驗收後循 PR 發布，保留其間新聞與圖片。
