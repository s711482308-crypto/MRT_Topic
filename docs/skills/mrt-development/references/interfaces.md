
# MRT 腳本與介面

本頁維護契約變更方法；規格與流程依下列來源維護。

| 介面 | 契約來源 |
| --- | --- |
| 啟停與開發命令 | [操作指引](operations.md)、[start.ps1](../../../../start.ps1)、[stop.ps1](../../../../stop.ps1) 的參數 |
| 後端啟動 CLI | [backend/server.py](../../../../backend/server.py) 的 argparse 宣告 |
| HTTP、WebSocket 與媒體 | [生命週期](runtime-lifecycle.md)、[API 路由](../../../../backend/src/server/api)、[請求型別](../../../../backend/src/server/types/requests.py) |
| 節點與設定 | [節點 SDK](node-sdk.md)、[公開匯出](../../../../backend/src/server/nodes/__init__.py) 與各節點 Schema |
| 套件資源、上傳與文案 | [資源與語言表](node-assets.md) |
| 模型匯出工具 | [模型說明](../../../../nodes/onnx_reid/resources/README.md)、[匯出 CLI](../../../../nodes/onnx_reid/export_osnet.py) |

新增自訂節點並驗證不需修改 server／client 核心時，依 [擴充驗證流程](node-extension-validation.md) 完成載入、設定、接線、執行與測後清理。

驗證超過四來源、影片／鏡頭混合的批次分析時，依 [批次驗證流程](batch-validation.md) 核對批次停止、控制斷線恢復、來源切換、對齊、Re-ID 隔離與資源清理。

- 先找宣告端、所有呼叫端與既有驗證；區分 CLI 參數、HTTP 資料、節點設定和執行接點，不用跨層轉交不相干型別。
- 變更名稱、預設、限制、錯誤或輸出形狀時，同步更新伺服端、client 契約、腳本呼叫及主要文件；既有相容格式要有明確的正規化入口。
- 改設定欄位時先修改 Pydantic 宣告，再核對 catalog、表單及保存後的設定能往返一致；Schema 與資源規則見節點 SDK。
- 以既有工具鏈驗證成功與失敗路徑；保留啟停的程序身分檢查、版本衝突及資源邊界。修改運算或媒體語意時，再讀取對應的後端、前端、推論或播放修改指引。
