# TurboRouter 隔離試行：GPT-6.1 Terra（預設不發稿）

SKYTICAL 後端的獨立、純文字 OpenAI Chat Completions adapter。
**先查模型目錄，不會自動生成或發布新聞。** 它不在正式自動發稿、
免費候選、付費預算或發布路徑上；既有模型、文章、預算完全不變。

## 唯一需要的 Secret

在 [SKYTICAL 的 GitHub Actions 新增 Secret](https://github.com/nnneeeooo-nnneeeooo/SKYTICAL/settings/secrets/actions/new)
填入 Name：`TURBOROUTER_API_KEY`；Value：TurboRouter 專用 API key。
不要在聊天、PR、命令列或版本庫貼出 key。也可使用獨立
`turborouter-preview` Environment secret 限制 main；不需設定任何 Variables。
不要提供既有 OpenAI、GitHub 或其他平台金鑰。

## 直接查詢 GPT-6.1 Terra

在 [Actions](https://github.com/nnneeeooo-nnneeeooo/SKYTICAL/actions/workflows/turborouter-preview.yml)
選 main，手動 Run workflow，維持預設（不勾確認，model 欄空白）。
程式會以此專用 key 對固定 `https://turborouter.net/v1/models` 發一個唯讀 GET，
只顯示符合安全格式的模型名稱，並找出回傳清單內唯一符合普通版 GPT-6.1 Terra 的 ID。
不猜 model ID，不選其他模型，不發起推論；沒找到或多個相符候選即停止。
清單只能證明供應商列出此 ID，不能證明真實模型身份、可用配額或計費。

## 可選的單次合成假稿測試

必須先確認官方授權和該**精確 ID** 的方案只使用免費/贈額、不額外扣款，
且專用 key 有供應商端硬上限、用盡不轉成付費。若找不到這些資訊，**不要執行推論**。
在同個手動工作流程中填入上一步實際列出的 GPT-6.1 Terra 精確 ID，
勾選已確認零額外費用及硬上限。程式先驗證當前目錄唯一匹配的 ID，再最多送一次
固定虛構雙語稿件的 Chat Completions 請求，無工具呼叫、轉址、重試或發布。
只顯示成功／阻擋診斷；不列出稿件、秘密或供應商原始回應。
即使測試成功，也只能證明該次相容協議回應符合本地 schema，模型名非獨立認證。
這個點選紀錄不能代替供應商費用保證。若不能確認硬上限，不可執行。
完全離線測試：`python -B tests/test_turborouter_preview.py`。

任何正式發稿啟用須另外驗證費率、真實模型品質、使用權限、資料處理與編輯覆核機制。
不會因為新增 Secret 就啟用未知費用或讓第三方寫進新聞網站。
