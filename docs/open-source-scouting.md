# SKYTICAL Open-source Scouting

更新日期：2026-12-30

## 公告相片堆疊（2026-12-30）

GitHub 查核的三個專案皆採 MIT 授權。採用 [daisyUI Stack](https://github.com/saadeghi/daisyui/blob/c20d12c92c51cefb5f26c95a9449ae3e9c3c4b11/packages/daisyui/src/components/stack.css)（12/10 更新，約 4.3 萬星）的五軌網格及前三層排序，將 Tailwind 指令展開為原生 CSS，加入白框與扇形角度。授權保留在 reader-layout.css。點擊時沿用 [The Art of Web 的 DOM 輪替做法](https://www.the-art-of-web.com/css/photo-rotator/)，不複製照片。[Swiper](https://github.com/nolimits4web/swiper)（12/29，約 4.2 萬星）的 Creative Effect 與 [Embla](https://github.com/davidjerleke/embla-carousel)（12/28，約 8,700 星）的拖曳輪播皆需額外 JavaScript，這次不引入。

## PR 回歸測試並行（2026-12-27）

| 專案 | 最近推送／Stars | 語言／授權 | 評估 |
| --- | --- | --- | --- |
| [T3 Code](https://github.com/pingdotgg/t3code/blob/main/.github/workflows/release.yml) | 2026-12-27／113,565 | TypeScript／MIT | 借鑑獨立工作並行、測試矩陣與下游等待相依工作的做法。本站把網站輸出檢查與其餘測試放在兩台標準 runner，各自保有檔案系統。 |
| [pytest-xdist](https://github.com/pytest-dev/pytest-xdist) | 2026-12-25／1,947 | Python／MIT | 僅在 PR 回歸安裝 3.9.0 版，以 loadfile 將檔案分配給三個工作程序。保留既有子程序隔離，建站完成後才並行讀取，避免同時清除 site/。 |
| [setup-uv](https://github.com/astral-sh/setup-uv) | 2026-12-24／942 | TypeScript／MIT | 可加速 Python 依賴安裝。最近 15 次成功回歸安裝中位數約 7 秒，先保留 setup-python 與 pip 快取。 |
| [checkout](https://github.com/actions/checkout) | 2026-12-04／9,101 | TypeScript／MIT | 回歸測試需要完整文章、模板與靜態資產，取出程式碼中位數約 3 秒，保留現有設定。 |

未搬用外部程式，正式建站不增加依賴。公開儲存庫的標準 GitHub runner 免費，未將測試或發布權限轉交其他供應商。

## AI 搜尋與來源追溯（2026-12-22）

| 專案 | 最近推送／Stars | 語言／授權 | 評估 |
| --- | --- | --- | --- |
| [jekyll-seo-tag](https://github.com/jekyll/jekyll-seo-tag) | 2026-09-29／1,733 | Ruby／MIT | 參考靜態頁面和 JSON-LD 共用中繼資料的方式，不引入 Jekyll 或第二條建站管線。 |
| [schema-org](https://github.com/spatie/schema-org) | 2026-12-18／1,514 | PHP／MIT | 參考 CreativeWork、ItemList 等型別關係，Python 直接輸出，不引入 Composer。 |
| [extruct](https://github.com/scrapinghub/extruct) | 2026-10-15／992 | Python／BSD-3-Clause | 多格式抽取可供日後驗證；本站以現有 HTML 解析器和 json 核對可見來源、標題與連結。 |
| [robotstxt](https://github.com/google/robotstxt) | 2026-04-01／3,482 | C++／Apache-2.0 | 複雜群組與萬用字元可參考 Google 解析器；本站只有單一通用群組，現有規則以標準庫驗證即可。 |

保留 Python/Jinja 靜態輸出、一般 HTML 連結、兩份 sitemap 與雙語 RSS，未搬用外部程式或新增依賴。`llms.txt` 僅是選用的目錄，不是搜尋平台收錄條件。

## 事件照片與圖說核對（2026-12-21）

| 專案 | 最近推送／Stars | 語言／授權 | 評估 |
| --- | --- | --- | --- |
| [Trafilatura](https://github.com/adbar/trafilatura) | 2026-12-15／7,358 | Python／Apache-2.0 | 可辨識新聞正文，但正文抽取可能捨棄附件，不能單靠頁面主圖判斷事件。 |
| [Metascraper](https://github.com/microlinkhq/metascraper) | 2026-12-19／2,759 | JavaScript／MIT | 借鑑多來源規則排序；不為圖片欄位另開 Node 程序。 |
| [extruct](https://github.com/scrapinghub/extruct) | 2026-10-15／992 | Python／BSD-3-Clause | 日後遇到僅在 JSON-LD 提供照片的來源可再評估；結構化資料仍不足以證明重用權或活動身分。 |

保留 requests、BeautifulSoup 和既有來源驗證。分別核對[中央社財經訊息平台供稿](https://www.cna.com.tw/business/notice)與[波音新聞室編輯用途](https://www.boeing.com/contact-us)的適用範圍，不搬用外部程式或新增依賴。

## 雙語 RSS 與主題訂閱（2026-12-21）

| 專案 | 最近推送／Stars | 語言／授權 | 評估 |
| --- | --- | --- | --- |
| [RSSHub](https://github.com/DIYgod/RSSHub) | 2026-12-21／47,741 | TypeScript／AGPL-3.0 | 參考分流、訂閱自我連結與分類。中央社公開路由本次回傳 403，不取代直連；自架需另維運 Node 服務。 |
| [RSS-Bridge](https://github.com/RSS-Bridge/rss-bridge) | 2026-12-21／9,417 | PHP／Unlicense | 缺少原生訂閱的來源可評估獨立轉接器，仍須追蹤原站版面及使用條款。 |
| [FreshRSS](https://github.com/FreshRSS/FreshRSS) | 2026-12-21／16,829 | PHP／AGPL-3.0 | 多來源訂閱與分類的閱讀器端參考，不在靜態站內另設資料庫。 |
| [Miniflux](https://github.com/miniflux/v2) | 2026-12-20／10,054 | Go／Apache-2.0 | 可用於後續驗收 GUID、去重及更新行為，無需引入 PostgreSQL。 |
| [feedparser](https://github.com/kurtmckee/feedparser) | 2026-11-02／2,470 | Python／BSD 類，GitHub 標示 NOASSERTION | 沿用既有依賴，離線測試兩種語言及各主題的解析結果。 |

GitHub Pages 直接提供靜態 XML，不經第三方轉送。保留原訂閱網址和文章永久連結，沿用主題頁的選稿條件。依 [RSS 2.0 規格](https://www.rssboard.org/rss-specification#ltsourcegtSubelementOfLtitemgt)，新聞原文和 PDF 不應寫成上游訂閱源，改以 `dcterms:references` 記錄。未搬用第三方程式或新增相依套件。

## 新聞配圖查詢與重用（2026-12-20）

| 專案 | 最近推送／Stars | 語言／授權 | 評估 |
| --- | --- | --- | --- |
| [mwclient](https://github.com/mwclient/mwclient) | 2026-07-28／349 | Python／MIT | MediaWiki 查詢與分頁可供參考，但仍需自行核對圖片授權和機型。 |
| [Pywikibot](https://github.com/wikimedia/pywikibot) | 2026-12-19／784 | Python／MIT | 分類與檔案中繼資料查詢完整，單一唯讀搜尋流程無需引入整套框架。 |
| [requests-cache](https://github.com/requests-cache/requests-cache) | 2026-12-16／1,518 | Python／BSD-2-Clause | 借鑑按請求參數共用回應的方式；只在單輪處理期間保留，不增加持久化後端。 |
| [airportsdata](https://github.com/mborsetti/airportsdata) | 2026-12-12／177 | Python／程式與資料分別授權 | 沿用已安裝套件和站內機場登錄表，將明確 IATA 代碼解析為正式名稱。 |

保留既有 requests、圖片來源核對與逐篇驗證。未搬用第三方程式或新增相依套件。

## Gemini 撰稿與相關報導（2026-11-30）

| 專案 | 最近提交／Stars | 語言／授權 | 可借鑑做法與導入成本 |
| --- | --- | --- | --- |
| [Gemini API Cookbook](https://github.com/google-gemini/cookbook) | 2026-11-30／18.1k | Python、JavaScript／Apache-2.0 | 比對 Embedding 2 相似度與 URL Context 的 API 範例。範例可作後續檢查，站方可沿用既有 REST 客戶端。 |
| [Google Gen AI SDK](https://github.com/googleapis/python-genai) | 2026-11-30／4.1k | Python／Apache-2.0 | 統一生成和嵌入 API 的型別與呼叫方式。可供後續評估，遷移會動到目前的錯誤分類、額度和回退邏輯。 |
| [Sentence Transformers](https://github.com/huggingface/sentence-transformers) | 2026-11-30／19.3k | Python／Apache-2.0 | 用向量相似度查找相關文件，亦可當成日後離線品質比較的候選。自架時需額外安裝模型與推論依賴。 |

這次沿用現有 Gemini 撰稿客戶端與靜態建站。Hydrogen 依既有來源及發稿規則撰稿，已取得正文的允許來源可在同一次呼叫使用 URL Context。Embedding 2 比對已發文章的雙語標題及摘要，GitHub Actions 快取向量，文章頁僅輸出相關文章連結。沒有移植第三方程式碼或新增套件。


## 排程 workflow 準時觸發（2026-11-23）

GitHub Actions 執行紀錄顯示 `hourly-update` 的 `schedule` 事件在 46 天內只送達 200 次（應約 1,090 次），其他排程 workflow 同樣短少；`workflow_dispatch` 則即時送達。以 GitHub repository metadata 比較可替代內建 cron 的觸發方式：

| 專案 | 最近推送／Stars | 語言／授權 | 導入判斷 |
| --- | --- | --- | --- |
| [cron-job.org](https://github.com/pschlan/cron-job.org) | 2026-11-15／2,158 | JavaScript／GPL-2.0 | 免費託管的外部定時器，可直接呼叫 dispatch API；需要站方帳號與一組僅限本 repo Actions 的 token，列為第二層保險。 |
| [Cloudflare Workers templates](https://github.com/cloudflare/templates) | 2026-11-20／2,182 | TypeScript／MIT | Cron Trigger 可定時呼叫 dispatch API，程式可入庫；同樣需要帳號與 token，並新增 Node 部署環境。 |
| [workflow-dispatch](https://github.com/benc-uk/workflow-dispatch) | 2026-09-02／399 | TypeScript／MIT | 在 job 內觸發其他 workflow；只需一次 REST 呼叫，不值得新增第三方 action。 |
| [repository-dispatch](https://github.com/peter-evans/repository-dispatch) | 2026-11-01／1,216 | TypeScript／MIT | 改用 `repository_dispatch` 事件；既有 workflow 已支援 `workflow_dispatch`，不需改事件型別。 |

本次採用不需任何外部帳號的 repo 內接力：`schedule-relay` 以單一常駐 job 讀取 `hourly`、`briefing`、`radar-snapshot`、`rare-aircraft-monitor` 既有的 cron 行，到點用 `GITHUB_TOKEN` 呼叫 `workflow_dispatch`，執行 5 小時後交棒給下一輪。原有 cron 全部保留，作為接力中斷時的重啟來源；cron 行仍是唯一的排程設定，修改後最遲在下一次交棒生效。沒有複製第三方程式碼或新增依賴。外部定時器（cron-job.org 或 Cloudflare）待站方提供帳號後另案加入。


## 航空短訊逐則配圖與輪播（2026-11-16）

| 專案 | 最近推送／Stars | 語言／授權 | 導入判斷 |
| --- | --- | --- | --- |
| [Embla](https://github.com/davidjerleke/embla-carousel) | 2026-11-01／8,476 | TypeScript／MIT | 無外觀預設的輪播核心；仍須新增初始化與控制邏輯。 |
| [Swiper](https://github.com/nolimits4web/swiper) | 2026-10-30／41,912 | TypeScript／MIT | 完整觸控輪播，功能超過此需求；新增依賴不利與既有頭條保持一致。 |
| [Keen Slider](https://github.com/rcbyr/keen-slider) | 2026-01-22／5,018 | TypeScript／MIT | 較輕量的滑動核心，但仍須重做現有的計時、暫停與版面保留。 |
| [Splide](https://github.com/Splidejs/splide) | 2024-07-08／5,368 | TypeScript／MIT | 最近推送較久，僅作對照。 |

資料來自 GitHub repository metadata。本次直接重用 SKYTICAL 首頁的同一段輪播程式，保留兩行標題、手機 10 秒輪播、滑動、圓點、焦點與滑鼠暫停及 reduced motion。沒有複製第三方程式碼、增加依賴或需要另案導入的套件。

## 例行新聞分流與每日彙整（2026-10-28）

先比較仍在更新的開源新聞分群專案；最近推送與使用規模取自 GitHub repository metadata，僅借鑑設計，未複製程式碼。

| 專案 | 最近推送／Stars | 語言／授權 | 架構與導入判斷 |
| --- | --- | --- | --- |
| [NewsPrism](https://github.com/moguiyu/NewsPrism) | 2026-10-27／18 | Python／MIT | 以模型按事件分群，形成跨來源摘要；需要額外模型呼叫與分群狀態。SKYTICAL 已有來源分組與證據核對，先不導入。 |
| [ContextNews news-pipeline](https://github.com/ContextNews/news-pipeline) | 2026-09-20／0 | Python／NOASSERTION | 含嵌入向量、實體辨識與 HDBSCAN 分群；依賴與維護成本高，且授權不明，不複製。 |
| [Jadro](https://github.com/MatejGadjo/jadro) | 2026-10-26／1 | Go／MIT | 用向量資料庫分群、依來源多樣性與時效排序；須引入資料庫與新執行環境，與靜態站不合。 |
| [WorldPulse](https://github.com/World-Pulse/WorldPulse) | 2026-10-28／4 | TypeScript／MIT | 同事件合併與跨來源計數可作設計參考；完整即時平台超出目前的定時新聞流程。 |

本次沿用既有 Python 分組、逐字引文核驗與 `roundup` 呈現契約，以保守規則分流、持久佇列和每日彙整完成需求。沒有值得在此需求中另建 issue／PR 引入的套件。


## 規則式官方公告短訊（2026-10-25）

以 GitHub API、README 與授權資料比較三個仍維護中的正文抽取專案；沒有複製程式碼或新增依賴。

| 專案 | 最近推送 | Stars | 語言／授權 | 架構、借鑑方向與額外複雜度 |
| --- | --- | --- | --- | --- |
| [Trafilatura](https://github.com/adbar/trafilatura) | 2026-10-23 | 7,021 | Python／Apache-2.0 | 正文、metadata 與重複段落抽取；有完整抽取流程，但本需求重點為已取得正文的欄位核驗，不需替換現有抽取器。 |
| [Mozilla Readability](https://github.com/mozilla/readability) | 2026-08-04 | 11,514 | JavaScript／Apache-2.0 | DOM 主要內容辨識；引入 Node／DOM 執行環境會增加 Python 新聞管線複雜度。 |
| [Goose3](https://github.com/goose3/goose3) | 2026-07-23 | 916 | Python（API 主要語言標為 HTML）／Apache-2.0 | 抽取文章正文與 metadata；增加另一套清理與設定，無法取代航空語意與欄位驗證。 |

採用既有 BeautifulSoup 正文段落與官方來源白名單，自行實作完整句型辨識及中英欄位模板。首次支援英文交機、航線啟用／恢復、每週增減班與機場設施啟閉的明確句型；不作任意全文翻譯。公告須是單一核准官方 URL、發布時間明確且在現有時效窗口內、正文非空、標題與核心實體相符，並通過既有逐字引文、欄位、專名與航空範圍核驗。否定、不確定、撤回、更正、多事件或不支援語句交回正常模型流程。先嘗試規則路徑，再做模型可用性探測，符合條件時零模型呼叫；獨立公告短訊格式與程式整理署名不改變一般稿件的篇幅契約。

## 雷達對應實機照片（2026-10-24）

查證官方 Photo API 文件與三個開源專案；不複製第三方實作。

| 專案 | 最近推送 | Stars | 語言／授權 | 比較與導入成本 |
| --- | --- | --- | --- | --- |
| [tar1090](https://github.com/wiedehopf/tar1090) | 2026-10-19 | 1,941 | JavaScript／NOASSERTION | 成熟 ADS-B 介面，參考選取航機再顯示資訊的流程；整套導入過重。 |
| [SkyWatcher](https://github.com/Sperryfreak01/SkyWatcher) | 2026-04-24 | 0 | JavaScript／未宣告授權 | 近期功能包含按 hex 查詢照片與攝影者署名；僅比較 API 整合方式，不使用其程式碼。 |
| [contrails](https://github.com/gauravdraj/contrails) | 2026-10-21 | 0 | JavaScript／MIT | 輕量 plane spotting、照片 metadata 快取；不導入其 Worker 與代理層。 |

採用原生瀏覽器 fetch 與現有 Leaflet popup，僅點選航機時依完整六位 ICAO hex 查詢照片。依 [Planespotters 官方規範](https://www.planespotters.net/photo/api) 保留 API 回傳的原始縮圖／原圖連結 URL、顯示攝影者文字署名；縮圖直接由顯示它的瀏覽器載入，不下載、重存或代理圖片。metadata 僅記憶體快取一小時、無照片十五分鐘；查無照片與失敗均不改用同機型其他實機。官方 hex 端點依已知現役實機查詢，未知 hex 由其資料庫對應註冊號；未加入機型 fallback 參數。

## 民航雷達介面與機型剪影（2026-10-24）

透過 GitHub 搜尋及官方 API 比較，僅借鑑地圖優先、機型剪影與選取資訊的互動概念，沒有複製第三方程式碼或圖示。

| 專案 | 最近推送 | Stars | 語言／授權 | 比較與導入成本 |
| --- | --- | --- | --- | --- |
| [tar1090](https://github.com/wiedehopf/tar1090) | 2026-10-19 | 1,941 | JavaScript／GitHub 標示 NOASSERTION | 完整 ADS-B 地圖、依機型顯示標記；整套接入會引入額外地圖與資料流程。本次自行繪製 SVG，不重用其授權未辨識素材。 |
| [dump1090](https://github.com/flightaware/dump1090) | 2026-10-19 | 1,149 | C／GitHub 標示 NOASSERTION | 接收解碼與地圖顯示；需要接收器與後端，超出靜態網站介面需求，沒有引用程式碼。 |
| [Leaflet](https://github.com/Leaflet/Leaflet) | 2026-10-23 | 45,771 | JavaScript／BSD-2-Clause | 既有地圖工具；沿用 divIcon、popup 與縮放控制就能完成，無新增依賴。 |

保留現有 OSM 圖磚、來源署名、民航安全過濾與快照時效限制。剪影由 SKYTICAL 原創，以明確 ICAO 機型代碼對應類別及相對尺寸；未知機型保留通用圖示，不由航空公司推測機型。符號尺寸以辨識為目的，並非地理比例。此階段不導入其他開源子系統。

## 團隊頁與創辦人介紹（2026-10-23）

透過 GitHub repository search、官方 API 與 README 比較三個仍在維護的個人網站主題。僅參考內容層級與版面設計，未複製程式碼或新增依賴。

| 專案 | 最近提交 | Stars | 語言／授權 | 架構、借鑑方向與導入成本 |
| --- | --- | --- | --- | --- |
| [al-folio](https://github.com/alshedivat/al-folio) | 2026-10-19 | 16,268 | HTML／MIT | Jekyll 個人網站；參考照片、個人介紹與內容分段。整套導入需要 Ruby／Jekyll，與現有建站流程重複。 |
| [Minimal Mistakes](https://github.com/mmistakes/minimal-mistakes) | 2026-10-09 | 13,588 | HTML／MIT | Jekyll 雙欄個人網站；參考介紹與主要內容的閱讀層級。需要 Jekyll 與 include-cache 外掛，不適合只為一頁加入。 |
| [Blowfish](https://github.com/nunocoracao/blowfish) | 2026-10-07 | 2,916 | HTML／MIT | Hugo 與 Tailwind CSS 4；參考響應式介紹頁。需要另一套建站與 CSS 工具，不導入。最近推送為 2026-10-21，與最近主分支提交日期分開記錄。 |

SKYTICAL 已有 Jinja2 共用導覽、雙語路徑與主題色票；保留現況，用一份雙語設定、一個版型與頁面限定 CSS 完成。使用創辦人提供的照片，以 CSS 控制顯示範圍，保留原始影像。沒有需要另開 issue 導入的套件。

## 日本突發飛安搜尋與來源零筆提示（2026-10-23）

本次透過 GitHub API 查證維護狀態、授權與 README，並實測日本語 RSS：

| 專案 | 最近推送 | Stars | 語言／授權 | 比較結果 |
| --- | --- | --- | --- | --- |
| [GNews](https://github.com/ranahaani/GNews) | 2026-10-09 | 1,018 | Python／MIT | 可參考語言、國家與查詢設定；SKYTICAL 已有 RSS 與來源署名流程，不需再加封裝。 |
| [google-news-scraper](https://github.com/lewisdonovan/google-news-scraper) | 2026-10-15 | 384 | JavaScript／MIT | v3 改用 RSS，部分功能仍需 Puppeteer；增加 Node／瀏覽器流程不符本次需求。 |
| [feedparser](https://github.com/kurtmckee/feedparser) | 2026-10-06 | 2,448 | Python／BSD 類授權，上游 API 標示 NOASSERTION | 已有依賴，保留現行 RSS 正規化；零筆健康判斷屬 SKYTICAL 作業狀態，放在既有抓取流程。 |
| [google-news-url-decoder](https://github.com/SSujitX/google-news-url-decoder) | 2026-10-18 | 302 | Python／MIT | 實測確認站內轉址後需簽章查詢才能取得原文。僅在既有 resolver 修補必要協定，不導入套件、批次系統或非同步架構；協定 context 的授權聲明保存在 `docs/licenses/google-news-url-decoder.txt`。 |

保留現有 requests、feedparser、BeautifulSoup 與來源／正文核驗。新增日本語搜尋與少量日文航空用語，所有解析失敗的 Google 連結仍不進入待稿；重要媒體連續三次成功抓取卻無可用新聞時才提示，低頻官方公告不套用此警示。原文解析相容修補屬現有功能 bugfix，沒有引入新套件或替換子系統。

## 撰稿模型搜尋評估（2026-10-18）

透過 GitHub API 查證下列搜尋專案；本次只比較設計，未複製程式碼。

| 專案 | 最近推送 | Stars | 語言／授權 | 可借鑑設計與導入成本 |
| --- | --- | --- | --- | --- |
| [MiniSearch](https://github.com/lucaong/minisearch) | 2025-09-16 | 6,173 | TypeScript／MIT | 欄位搜尋與結果過濾；需新增瀏覽器套件及索引流程。 |
| [FlexSearch](https://github.com/nextapps-de/flexsearch) | 2026-06-28 | 13,807 | JavaScript／Apache-2.0 | 文件欄位與標籤索引；設定與打包成本高於目前需求。 |
| [Fuse](https://github.com/krisk/Fuse) | 2026-08-09 | 20,506 | JavaScript／Apache-2.0 | 多欄位搜尋；模糊比對可能混淆精確模型版本。 |

SKYTICAL 已有靜態 JSON 索引與零套件搜尋。本次保留現況，將公開模型署名加入獨立欄位，再以模型名稱篩選結果；支援連寫與連字號，模型條件不套用放寬比對。這樣可避免內部 provider ID 進入公開索引，也不需要新增依賴。MiniSearch 的欄位過濾可留待資料量成長後評估，目前不導入。

這份文件記錄在新增功能前值得研究的成熟 GitHub 專案。它不是依賴清單，也不代表應直接導入；每次實作仍需先和 SKYTICAL 現有架構、授權、維護成本與新聞核驗要求比較。

## 評估原則

1. 最近仍有維護活動，且不是已封存專案。
2. 功能直接對應 SKYTICAL 的抓取、抽取、去重、搜尋、SEO 或新聞資料處理。
3. 優先選擇授權清楚、Python 生態成熟、可局部借鑑的方案。
4. 不因 stars 高就直接導入；若現有 deterministic 流程更便宜、更透明，就保留現況。
5. 複製或修改第三方程式碼前，另外確認 LICENSE 與 attribution 義務。

## 第一批值得研究的專案

### adbar/trafilatura

- GitHub: https://github.com/adbar/trafilatura
- 方向：網頁正文與 metadata 抽取、文字清理、爬取。
- 授權：Apache-2.0。
- SKYTICAL 可研究：當 RSS 只有摘要時，用於補抓官方／新聞頁面的主要正文與 metadata；特別適合拿來和目前 HTML 抽取 fallback 做準確率比較。
- 導入前驗證：抓取規範、robots／來源條款、對動態網站的成功率，以及是否會提高 workflow 執行時間。

### fhamborg/news-please

- GitHub: https://github.com/fhamborg/news-please
- 方向：新聞網站 crawler + article information extraction。
- 授權：Apache-2.0。
- SKYTICAL 可研究：新聞日期、作者、正文等 metadata 的解析方式，以及多新聞站點 extraction pipeline 的設計。
- 建議：以架構與測試案例為主，不直接把完整 crawler 帶進來，避免讓目前來源白名單模型變得過重。

### kurtmckee/feedparser

- GitHub: https://github.com/kurtmckee/feedparser
- 方向：Python RSS / Atom parsing。
- SKYTICAL 可研究：異常 feed、日期格式與 namespace 的容錯處理。
- 建議：若 SKYTICAL 已使用 feedparser，將它視為上游基準；新增自訂解析器前先確認是否已有原生處理方式。

### huggingface/sentence-transformers

- GitHub: https://github.com/huggingface/sentence-transformers
- 方向：sentence embeddings、semantic similarity、retrieval。
- 授權：Apache-2.0。
- SKYTICAL 可研究：跨來源標題／摘要的語意去重與事件分群 benchmark。
- 注意：目前 deterministic URL + title similarity 流程成本低、可解釋；只有在實測能明顯降低跨語言或改寫標題漏網率時才值得導入，且應避免讓去重必須依賴 GPU 或遠端 API。

### AndyTheFactory/newspaper4k

- GitHub: https://github.com/AndyTheFactory/newspaper4k
- 方向：新聞文章、標題與 metadata extraction。
- 授權：MIT。
- SKYTICAL 可研究：作為 trafilatura 的對照組，測試不同新聞來源的正文與發布日期抽取表現。

## SKYTICAL 優先研究題目

### P1 — 正文抽取 fallback benchmark

**狀態：已建立可重跑 benchmark（`benchmarks/fulltext_benchmark.py` + `fulltext-benchmark` 手動 workflow）。正式管線尚未改動。**

目標：挑 20–30 個目前常見來源，使用現行抽取器、Trafilatura、Newspaper4k 比較：
- 成功率
- 正文乾淨度
- 發布日期／作者 metadata 正確率
- 執行時間
- 失敗時是否可安全 fallback

只有結果顯著優於現況才導入。

執行方式：GitHub Actions → `fulltext-benchmark` → Run workflow。報告會寫入 Actions Step Summary，並上傳 `fulltext-benchmark` artifact。每個 URL 只抓一次，同一份 HTML 交給所有抽取器，並沿用現有 allowlist、robots 與 redirect host 驗證。

### P1 — 去重漏網率 benchmark

**狀態：已建立可重跑 benchmark（`benchmarks/dedupe_benchmark.py` + `benchmarks/dedupe_pairs.json` + `dedupe-benchmark` 手動 workflow）。正式 `pipeline/dedupe.py` 尚未改動。**

資料集目前含 30 組航空新聞標題配對（15 組同事件、15 組不同事件），涵蓋中英文／跨語言、相似機型、同航空公司不同事件等容易誤判的情境。benchmark 比較現行 deterministic `same_event()` 與 `sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2`，並輸出 precision、recall、F1、accuracy、執行時間與誤判案例。

執行方式：GitHub Actions → `dedupe-benchmark` → Run workflow。結果會寫入 Actions Step Summary 並上傳 artifact。

**導入門檻：**不得只因單次 F1 較高就切換 production。至少還要擴充獨立 holdout 樣本，確認 false positive 沒有明顯上升，並評估 CPU 執行時間、模型下載／快取與 Actions 成本後，才可另開 PR 做 production experiment。

### P2 — GitHub 專案搜尋成為新功能預設步驟

**狀態：已完成。`AGENTS.md` 已將 GitHub-first 技術偵察設為新功能／子系統替換的預設流程。**

之後新增：
- 新聞抓取方式
- SEO／sitemap
- 搜尋
- article clustering
- source verification
- 航班／航空器資料處理
- GitHub Actions 自動化

都先搜尋 3–5 個直接相關專案，再決定自己實作或導入套件。

## 不做的事

- 不把 GitHub 當大量圖片、影片或無上限資料倉庫。
- 不把第三方 repo 整份 vendoring 進 SKYTICAL，只因為「可能以後會用」。
- 不為了 GitHub SEO 複製每篇新聞全文到 repository。
- 不把公開原始碼視為沒有授權限制。

## 目前結論

### 2026-10-06 — Sites 暖備援調查

以下比較用於判斷獨立 RSS／儲存與 Python runtime；未複製第三方程式碼、
未新增 production 依賴。詳細備援能力及驗收見 `docs/sites-standby.md`。

| 專案 | 最近 push（UTC 日期）／stars | 語言／授權 | 可參考架構 | 導入成本與決定 |
| --- | --- | --- | --- | --- |
| [acviana/cloud-reader](https://github.com/acviana/cloud-reader) | 2026-03-28／0 | TypeScript／API 未標示授權 | Workers、D1、RSS 與靜態 UI | 架構參考；未確認授權，不搬用程式碼 |
| [johnwmail/tsrss](https://github.com/johnwmail/tsrss) | 2026-09-09／7 | TypeScript／MIT | RSS 服務及部署方式 | 須重新接上來源核驗與事件去重，保留既有管線 |
| [cloudflare/workers-py](https://github.com/cloudflare/workers-py) | 2026-10-06／120 | Python／MIT | Pyodide Python Workers | 不等同一般 CPython；套件及 runtime 契約需測試，暫不導入 |
| [thematters/matters-rss-service](https://github.com/thematters/matters-rss-service) | 2026-08-02／2 | JavaScript／MIT | RSS 來源整理服務 | 無法代替既有撰稿／證據核驗／發布管線，僅參考 |

結論：既有 Python 管線的核驗規則較完整，暫時不為備援重寫成另一套 RSS
服務。本次僅實作可重跑的閱讀快照匯出；全系統接管須有獨立執行器、
資料持久化與故障演練，不能把 Sites 靜態頁面視為完整接管。

截至 2026-09-26，GitHub-first 階段可在不碰 production 的項目已完成：

- 正文抽取比較工具與手動 workflow 已建立。
- 去重／事件分群比較工具、標註資料集與手動 workflow 已建立。
- GitHub-first 規則已寫入 `AGENTS.md`。
- benchmark 依賴均與 production requirements 分離。

下一步只剩「依 benchmark 真實結果決定是否導入」。在沒有實測報告前，不直接替換 `pipeline/fulltext.py` 或 `pipeline/dedupe.py`，避免為了套件而增加 production 風險。

## 模型新聞搜尋入口（2026-10-29）

比較 openai/openai-python（31,995 stars、Apache-2.0、2026-10-29 仍維護）、openai/openai-agents-python（30,371 stars、MIT、2026-10-27 仍維護）及 BerriAI/litellm（62,297 stars、2026-10-29 仍維護；GitHub 未能辨識單一授權，因此不引用程式碼）。前者適合標準 Responses SDK；Agents 適合多工具調度；LiteLLM 適合多平台閘道。現有快報已以 requests 接入 Responses web_search 與用量記錄，重用該入口較輕量，不新增 SDK、agent loop 或外部搜尋服務，沒有複製第三方程式碼。

## 雲端機場 IATA 全量核驗（2026-11-01）

比較 mborsetti/airportsdata（169 stars、Python、2026-10-30 最近 push；API 授權為
NOASSERTION）、promptfoo/promptfoo（26,669 stars、TypeScript、MIT、2026-10-31
最近 push）與 567-labs/instructor（14,085 stars、Python、MIT、2026-10-26 最近
push）。前者適合本機代碼核驗，後兩者分別可參考固定樣本回歸評測與結構化輸出
驗證。保留 repository 已採用的 airportsdata、requests provider 與機場核驗規則，
以 GitHub 原生排程執行 Luna MAX；不新增代理框架、外部排程服務或 production
依賴，不複製第三方程式碼。本次只啟用獨立的四小時檢查，不發布先前未上線的
Luna 備援與審稿改動。實作與限制見 `docs/cloud-iata-audit.md`。
## Luna 預算與來源比對審稿（2026-11-01）

| 專案 | 最近 push（UTC）／stars | 語言／授權 | 借鑑方向與導入成本 |
| --- | --- | --- | --- |
| [BerriAI/litellm](https://github.com/BerriAI/litellm) | 2026-10-31／62,437 | Python／API 為 NOASSERTION | 多平台路由、預算與失敗分類；整套 proxy 超出本站所需，未確認可搬用授權，不引用程式碼 |
| [promptfoo/promptfoo](https://github.com/promptfoo/promptfoo) | 2026-10-31／26,669 | TypeScript／MIT | 固定樣本、回歸評測；加入 Node 評測環境會增加 production 複雜度，僅參考測試方法 |
| [567-labs/instructor](https://github.com/567-labs/instructor) | 2026-10-26／14,085 | Python／MIT | 結構化輸出與驗證回饋修復；本站已有 JSON Schema 與來源核驗，不另加 Pydantic／SDK 依賴 |

本次保留現有 requests provider 及機器核驗，新增小型 HTTP 前預留帳本、固定雜湊
抽樣、來源逐字引句驗證與離線回歸測試。未複製第三方程式碼、未新增 production
依賴；未決定導入上述套件，因此不建立套件導入 issue／PR。

## 私人流量儀表板重新設計（2026-11-07）

| 專案 | 最近 push（UTC）／stars | 語言／授權 | 可參考設計與導入成本 |
| --- | --- | --- | --- |
| [umami-software/umami](https://github.com/umami-software/umami) | 2026-11-04／39,958 | TypeScript／MIT | 指標切換、時間範圍、來源排名；完整服務需額外資料庫與應用部署 |
| [plausible/analytics](https://github.com/plausible/analytics) | 2026-11-06／29,783 | Elixir／AGPL-3.0 | 單頁流量閱讀順序、來源占比；完整服務增加伺服器與資料維護 |
| [matomo-org/matomo](https://github.com/matomo-org/matomo) | 2026-11-06／22,009 | PHP／GPL-3.0 | 日期選擇與可檢查的數據明細；完整分析平台超出本次介面需求 |

以上中繼資料於本次以 GitHub API 查核。保留原有 GA4 Data API、Google 唯讀 OAuth、原生 JavaScript 與 Jinja 版型，不更換蒐集機制、不增加 production 依賴，也未複製第三方程式碼。僅參考閱讀層級與互動模式，無套件導入計畫。

設計採 design-taste-frontend 的 framed-sheet（seed 407334714），保留 SKYTICAL 品牌與系統字體；橘色僅標示主要數據。首要問題是「選定期間有多少閱讀，讀者從哪裡來？」以數值刻度、可逐日查看的趨勢與來源占比作答。現有資料沒有累積目標，不採用 direction sheet 的重複累積圖；保留一張可切換指標的日趨勢圖。測試資料只用於離線驗證，不會發布到正式頁面。

## 私人流量儀表板持續登入（2026-11-07）

| 專案 | 最近 push（UTC）／stars | 語言／授權 | 比較結果 |
| --- | --- | --- | --- |
| [googleworkspace/apps-script-samples](https://github.com/googleworkspace/apps-script-samples) | 2026-07-30／5,266 | JavaScript／Apache-2.0 | Google 代管授權及 Analytics Data 進階服務，適合單一擁有者，不需另一組用戶端密鑰 |
| [google/clasp](https://github.com/google/clasp) | 2026-11-02／5,903 | TypeScript／Apache-2.0 | 可用於 Apps Script 原始碼部署；需要另外授權部署工具，本次先使用既有登入的官方編輯器 |
| [googleapis/google-api-nodejs-client](https://github.com/googleapis/google-api-nodejs-client) | 2026-10-30／12,287 | TypeScript／Apache-2.0 | 標準 OAuth refresh token 管理，但需額外後端、密鑰與安全工作階段儲存 |

中繼資料已於 GitHub API 查核。採 Google Apps Script 的擁有者專用 Web app，保留 GA4 唯讀範圍，Google 端管理授權，前端不儲存 refresh token 或用戶端密鑰。共用既有儀表板 UI 與統計查詢，保留 GitHub Pages 與瀏覽器 OAuth 備用入口。沒有複製第三方程式碼，也沒有新增 production 套件。部署與驗證條件見 `docs/private-traffic-dashboard.md`；只有確認 Google 端僅限擁有者及報表正常後才設定入口導向。

## 來源補查與可重試新聞（2026-11-16）

| 專案 | 最近 push（UTC）／stars | 語言／授權 | 評估 |
| --- | --- | --- | --- |
| [adbar/trafilatura](https://github.com/adbar/trafilatura) | 2026-11-13／7,130 | Python／Apache-2.0 | 可借鑑正文與來源區分；現有擷取器已有機器引句核驗，換套件不能解決來源白名單與拒稿誤消耗 |
| [langchain-ai/langgraph](https://github.com/langchain-ai/langgraph) | 2026-11-15／44,992 | Python／MIT | 可借鑑持久化狀態與重試；本站已有 RetryLedger，導入圖形編排增加依賴與遷移範圍 |
| [openai/openai-agents-python](https://github.com/openai/openai-agents-python) | 2026-11-15／30,693 | Python／MIT | 可借鑑工具檢索與輸出核驗分離；本站沿用 Responses、requests 與既有費用帳本 |

以上以 GitHub API 查核。此次不複製程式碼、不增加套件；保留現有管線，將來源不足與最終題材退稿分開，Terra 僅提供實際檢索到的網址，再由管線獨立擷取正文作證據。


## 雙語近期更新通知（2026-11-17）

| 專案 | 最近push（UTC）／stars | 語言／授權 | 比較結果 |
| --- | --- | --- | --- |
| [KittyGiraudel/a11y-dialog](https://github.com/KittyGiraudel/a11y-dialog) | 2026-11-16／2,491 | TypeScript／MIT | 輕量無障礙對話框；本站原生dialog已能處理焦點與Escape，無須新增執行期套件 |
| [radix-ui/primitives](https://github.com/radix-ui/primitives) | 2026-10-14／19,506 | TypeScript／MIT | 完整React互動元件；目前Jinja靜態網站導入框架成本較高 |
| [tailwindlabs/headlessui](https://github.com/tailwindlabs/headlessui) | 2026-04-13／28,830 | TypeScript／MIT | React／Vue無樣式互動元件；本站維持原生HTML、CSS、JavaScript較輕量 |

中繼資料已以GitHub API查核。採用原生dialog、localStorage及可用時的Web Locks，不複製第三方程式碼、不增加正式站依賴。沿用現有翼標與團隊動畫；雙語內容由既有changelog離線整理，Playwright只用於公開CI的桌機與手機驗證。

## 刊前證據核對（2026-12-31）

GitHub 查核 [htmldate](https://github.com/adbar/htmldate)（12/29，原始日期與修改日期）、[Trafilatura](https://github.com/adbar/trafilatura)（12/29，正文抽取）、[RapidFuzz](https://github.com/rapidfuzz/RapidFuzz)（12/29，近似字串比對）。本次沿用現有正文與標準庫，在稿件資料內查日期、比對原句及適航指令。另跑網頁抽取會增加處理成本，近似比對也可能混淆同機型不同指令，未引入套件或外部程式碼。
