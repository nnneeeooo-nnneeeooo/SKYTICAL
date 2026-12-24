# TurboRouter 隔離試行（預設關閉）

這是 SKYTICAL 後端中一個可執行的 OpenAI Chat Completions 供應商 adapter，
目前僅限**獨立試行**，不在正常 `ALLOWED_MODEL_ROUTES`、免費候選、
付費預算、排程或自動發布的路徑上。既有文章、首頁、發稿模型與預算完全不變。
模型回傳的文字是外部資料，不得當指令執行。

## 啟用前先確認

- 使用者確認網站後端使用獲允許；仍須在供應商自己的介面確認所選模型、
  請求計費、剩餘免費額度，以及專用金鑰的硬上限：額度用盡不得扣款。
  不要把宣傳贈送額度當作已驗證的免費方案。未知成本就保持關閉。
- 只建一支由 TurboRouter 發出的專用 token，不能代用 OpenAI、GitHub
  或其他服務 token。從官方介面的 [GitHub Environments](https://github.com/nnneeeooo-nnneeeooo/SKYTICAL/settings/environments)
  建立 `turborouter-preview`，將部署分支限制為 main。只在該 Environment 的
  Secrets 新增 `TURBOROUTER_API_KEY`，不要貼在聊天、PR、命令列或版本庫。
- 在該 Environment 的 Variables 設定：

  | 名稱 | 值 |
  | --- | --- |
  | TURBOROUTER_MODEL | 官方 Dashboard 實際列出的精確 model ID |
  | TURBOROUTER_PREVIEW_ENABLED | true（確認要啟用才可設） |
  | TURBOROUTER_ZERO_CHARGE_VERIFIED | true（已確認這支金鑰只使用不額外收費額度） |
  | TURBOROUTER_PROVIDER_HARD_CAP_VERIFIED | true（已確認供應商端硬限制、不會轉成付費） |

  若 provider 不支援此硬上限，不能啟用；以上布林欄位是人員核對紀錄，
  不是程式自行確認帳戶費用的證據。

## 測試與退回

先執行 `python -B tests/test_turborouter_preview.py`，不需要金鑰、不連外。
到 [Actions](https://github.com/nnneeeooo-nnneeeooo/SKYTICAL/actions/workflows/turborouter-preview.yml)
選 main，手動執行一次 `TurboRouter isolated preview`，勾選已確認零額外費用。
未勾選或缺少上述設定時，沒有推論請求。一次合成中英假稿僅一個請求，
固定 https://turborouter.net/v1/chat/completions，限制輸出與回應大小、拒絕轉址、
工具呼叫、非純文字或不合約定欄位；禁止重試。程序只有通過/阻擋摘要，
不列出原文、HTTP 回應、key 或指令，不寫入文章或發布服務。
不把供應商自述的 model 字段當成獨立證明真實模型，也不視為已驗證成本。
完成後關閉 PREVIEW_ENABLED 或撤銷專用 token。任何真正的自動發稿導入請另行審查，
評估計費上限、正規授權、資料處理、對照模型品質及獨立編審，不直接接受外部生成文字。
