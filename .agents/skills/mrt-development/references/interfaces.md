# 腳本與公開介面

| 修改範圍 | 宣告／必要指引 |
| --- | --- |
| 啟停／CLI | [start.ps1](../../../../start.ps1)、[stop.ps1](../../../../stop.ps1)、[server.py](../../../../backend/server.py)；[操作](operations.md) |
| HTTP／WebSocket／媒體 | [api](../../../../backend/src/server/api)、[requests.py](../../../../backend/src/server/types/requests.py)；[生命週期](runtime-lifecycle.md) |
| 節點／設定 | [server.nodes](../../../../backend/src/server/nodes/__init__.py)、各節點 Schema；[SDK](node-sdk.md) |
| 資源／節點文案 | [資源與語言表](node-assets.md) |
| Re-ID 匯出 | [模型說明](../../../../nodes/onnx_reid/resources/README.md)、[匯出 CLI](../../../../nodes/onnx_reid/export_osnet.py) |

- 改名稱、預設、限制、錯誤或輸出形狀，同步宣告、server、client、腳本及使用文件；CLI／傳輸／設定／執行接點型別各留其邊界。
- 設定先改 Pydantic，再驗 catalog → 表單 → 保存 → 再讀能往返；舊格式在明確入口純資料正規化，不在各呼叫端分別猜測。
- 保留程序身分檢查、revision 衝突與資源邊界。驗證自訂擴充才讀 [節點驗證](node-extension-validation.md)；超過四來源／混合來源才讀 [批次驗證](batch-validation.md)。
