# 雙語近期更新通知

中英文公開頁面共用 templates/_update_notice.html、static/update-notice.css 及 static/update-notice.js。原生 dialog 覆蓋在目前頁面上；右上角叉叉、繼續閱讀及 Escape 都只關閉浮窗。內容可在浮窗內捲動，關閉鍵和底部按鈕固定；翼標共用團隊頁的圖像與動畫 CSS，遵守減少動態設定。

## 已讀狀態

讀者按頂列公告按鈕才會開啟浮窗。首次造訪、重整、切換語言與返回快取頁面都只同步未讀圓點。已移除三小時計時與自動開啟機制。建站時將最近一期同日的雙語公告內容雜湊，排除過期項目、樣式及站長留言。成功開啟後，將版本存入同來源 localStorage 的 skytical:update-notice:read:v1。儲存受限時僅保留本頁狀態。

## 內容維護

pipeline/update_notice.py 在每次建站時讀取 config/changelog.json，整理近十四天內、日期有效且具中英文內容的紀錄。紀錄可附有效的提交 SHA，無對應提交的公告用 `commit: null`。產生過程完全離線，不呼叫模型或 GitHub API，也不依賴 checkout 是否具有完整 Git 歷史。

網站更新公告只收錄對讀者有具體影響且值得主動告知的功能新增、改善、修復或服務恢復。例如切換語言時保留搜尋條件、在文章頁直接開啟相關報導，或修復導致快報無法更新的問題。標題和內文先寫讀者能做什麼、操作有何改變，或哪項功能已恢復。中英文應使用相同的日期、適用範圍與限制。

整理候選項目時，以實際對讀者生效的時間及最後一則公告涵蓋的內容為準。對照正式站、部署紀錄和 GitHub 變更，補查已上線但前期漏列的功能。正式站可操作的功能應抽查實際頁面。服務修復應有故障與修復依據，效能宣稱應有實測結果。

手動補稿、補圖、單篇換圖、文字微調及個別報導更正沿用原有文章與編輯流程。模型、排程、成本、部署等內部調整，只有產生已查證、對讀者有具體影響的功能改善或服務修復時，才以該影響撰寫公告。有符合門檻的新項目時，再更新讀者公告及對應的雙語更新紀錄。沒有符合門檻的項目時，保留現有公告內容與日期。

主要功能獨立呈現。同一主題沿用最新說明，相關的小幅改善可合併成一項。合併項目使用最近更新日期，前端只顯示MM/DD。

符合刊登門檻的紀錄可用選填 notice.importance 設為 major 或 minor，調整是否獨立呈現；讀者畫面隱藏分類標籤。通知會隨建站更新。

`notice.highlight: true` 會使用重要公告配色。可用 `notice.title.zh` 與 `notice.title.en` 指定雙語標題。若內文第一行與指定標題相同，浮窗只顯示一次標題。`notice.link` 的 `label` 與 HTTPS `href` 可將內文第一次出現的指定文字轉成連結。

## 站長留言與公告的固定寫法

站長留言寫在 `config/station-note.json` 的 `messages.zh` 和 `messages.en`。兩種語言分別撰寫，保留 neo 的第一人稱口吻。`enabled` 控制是否顯示。公告標題、內文和站長留言都用純文字，不加 HTML、手寫字元或顏色標記。

| 寫法 | 公告浮窗的顯示方式 |
| --- | --- |
| SKYTICAL | 粗體品牌字，沿用翼標的紅、橙、金漸層。深色和 8bit 主題用較亮的漸層。 |
| 內文中的 neo | 每次提到名字時，n、e、o 依序套用翼標紅、橙、金。8bit 主題沿用像素字色。 |
| 站長留言最後一行單獨寫 neo | 使用手寫風斜體署名，略向上傾，加一道橙色弧線。另起一行，前後不加破折號、括號或句號。中英文都這樣落款。 |

寫「我是neo。」時，名字和中文之間不用空格。機型 A320neo 和 A321neo 保留原樣。一般更新項目不用署名。讀者要聯絡站長時，中文寫「不吝賜教」，英文寫「email me」。這段文字會連到 `contactEmail` 所指定的團隊公開信箱，不必在內文貼信箱或連結。若更換連結用語，請同步更新 `pipeline/update_notice.py` 的 `emailLabel`。

JSON 中用 `\n\n` 分段，用 `\nneo` 署名。以下是格式範例，日後依當期留言換掉內文。

~~~json
{
  "zh": "我是neo。謝謝你這一年常來SKYTICAL看新聞。\n\n對網站有什麼建議，請不吝賜教。祝各位佳節愉快！\nneo",
  "en": "It’s neo. Thanks for reading SKYTICAL this year.\n\nPlease email me with any suggestions for the site. Happy holidays!\nneo"
}
~~~

顯示規則放在 `static/update-notice.js`，使用安全的 DOM 文字節點。`static/update-notice.css` 分別用 `.station-brand`、`.neo-signature`、`.station-signoff` 控制品牌字、內文人名和落款。每次換稿都要在手機和桌機確認署名完整可見、寄信連結正確，且圖文不重疊。

## 檢查

- python tests/test_update_notice.py：雙語對應、來源門檻、同主題去重、日期及正式版型。
- node tests/test_update_notice.js：新舊版本、空公告、品牌字、姓名與獨立署名。
- python tests/browser/notice_check.py：Chromium實際操作，涵蓋中英文320／390／768／1440px、跨語言／分頁已讀、關閉、捲動、照片、來信連結及減少動態。
- update-notice-browser workflow 會保存畫面與檢查結果；上線後可手動帶入 https://skytical.tech 驗證正式站。

## 手動開啟與主題

頂列公告按鈕可隨時重看。點擊或觸碰遮罩會關閉公告；從內文拖曳到外面不會誤關，關閉後焦點返回原按鈕或手機選單。內容區保留原生捲動並隱藏捲動軸。

header.css共用中英文與裝置尺寸，8bit使用相同的新版手機／平板配置，保留像素字體、方形控制項與深藍金色主題。

## 手機展開與留言照片

手機頂部直接顯示公告及社群按鈕、語言與主題控制；所有導覽連結展開為兩列，沒有更多選單按鈕。reader-layout維持桌機／平板原本行為及跨尺寸還原。

留言照片沿用 templates/_update_notice.html 的站長照片欄位。這期的 static/neo-year-end.jpg 只保留留言照片框內的畫面（360 × 468）。本機可用原圖檢視取景，發布前只保留核准的取景範圍，不發布完整原圖或本機預覽。先量測原有留言區的尺寸，再於相同面積內放大照片框；文字尺寸維持不變，手機行距微調至1.7，所有內容須保持於邊界內。開啟、尺寸或字體改變時重新計算。
