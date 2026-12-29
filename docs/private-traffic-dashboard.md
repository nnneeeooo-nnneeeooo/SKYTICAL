# SKYTICAL 私人流量儀表板

## Google 代管的持續登入

`apps/traffic-session/` 提供 Google Apps Script 後端。Google 在伺服器端保留及延續授權，瀏覽器透過 `google.script.run` 查詢報表；Google 存取權杖不會傳到前端，也不需要儲存用戶端密鑰。必須部署為 **以部署者身分執行（USER_DEPLOYING）／僅限自己（MYSELF）**，不得選擇所有人或匿名存取。

部署時使用該目錄的 `Code.gs` 與 `appsscript.json`，在指令碼屬性設定既有的 `GA4_PROPERTY_ID`。權限限定為 GA4 唯讀與讀取本站固定 UI 位址所需的外部連線；不包含 Drive、Gmail 或寫入 Analytics 的權限。Analytics Data 進階服務由 manifest 啟用。首次需完成 Google 授權；之後可持續使用，但 Google 帳號登出、權限撤銷或組織政策要求重新驗證時仍需登入。

確認部署的存取權為僅限自己、實際報表可讀取，以及重新開啟不再顯示應用程式授權畫面後，將正式 `/exec` 網址設定為 repository Actions variable `SKYTICAL_TRAFFIC_APP_URL`。建站只接受 `https://script.google.com/macros/s/<部署ID>/exec` 格式。從原私人入口按「使用 Google 帳號登入」，即可在新分頁查看報表。hourly、briefing 與 manual-article-deploy 都會帶入這項設定。

後端從本站的 `assets/traffic-dashboard-app.html` 取得共用 UI，後續介面更新可沿用一般 GitHub Pages 部署。該資產只有介面，不包含 GA4 資源 ID、報表資料或權杖；從公開網址直接開啟無法取得私人報表。報表後端僅接受固定 GA4 資源與受限的唯讀指標、維度、來源篩選及最多 366 天的日期範圍。

私人入口保留原網址，補稿臺位於同一網址下的 `draft/`。入口不讀取瀏覽器儲存的 ID。部署網址未設定或格式錯誤時，入口會提示管理員設定服務並停止登入。

## 資料來源與解釋

- 活躍使用者：\`activeUsers\`；工作階段：\`sessions\`；頁面瀏覽：\`screenPageViews\`；互動率：\`engagementRate\`
- Facebook 導流：\`sessionSource\` 來源符合 Facebook／FB 的工作階段，不等於 Facebook 貼文按讚數，也無法追溯安裝 GA4 前的訪客。
- 每日趨勢依日期統計 \`sessions\`；來源排行依 \`sessionSourceMedium\`；熱門文章依 \`pagePath\` 的瀏覽量。頁面包含當日資料，GA4 可能延遲處理。

## 故障排除

- 平板顯示 Google「目前無法開啟這個檔案」：將 `/exec` 網址直接貼到 Safari 私密視窗或 Chrome 無痕分頁的網址列，並只登入部署儀表板的 Google 帳號。[Apps Script 多帳號說明](https://developers.google.com/apps-script/guides/support/troubleshooting#issues_with_multiple_google_accounts)
- \`403 PERMISSION_DENIED\`：確認 Google Cloud 已啟用 Data API、登入帳號能檢視 GA4 資源，以及數字 Property ID 正確。
- 完全沒有資料：GA4 追蹤標籤是否已成功安裝、是否有新訪客，以及資料是否仍在處理。歷史流量無法補回。
- 此頁只用於讀取；**不要**在前端、儲存庫或網址加入 Google API secret、service account JSON、access token。

## 深入分析與版本相容

總覽載入後選報表、篩選條件再按「查詢」。表格標題顯示取樣期間與讀取時間，搜尋與反向排序只作用於已取得的前 100 筆。相同查詢在當頁快取五分鐘，上限 24 組。換日期後先更新總覽，再查詢深入分析。讀取失敗時依表格日期辨認上次成功結果。

Apps Script 以總覽回傳的 `trafficVersion: 2` 宣告能力。舊版可沿用原有五組查詢。擁有者更新時在原專案替換 `apps/traffic-session/Code.gs`，保留原指令碼屬性與 manifest，依序選部署、管理部署作業、編輯、新版本，沿用執行身分「我」、存取權「只有我」與原入口。重新開啟後驗證總覽及「讀者互動品質與前期比較」。需要回退時在相同部署選前版。

互動時間、流量區隔、資料門檻與事件比值詳見[量測定義](reader-analytics.md)。
