# MRT 後端

模組及交易以 [架構邊界](architecture.md) 為準，工作交互見 [生命週期](runtime-lifecycle.md)，節點擴充介面見 [SDK](node-sdk.md)。

- 改應用操作時，沿 API 與領域服務追蹤呼叫，跨服務交易由 workbench 協調；避免為單純查詢／停止新增轉發層。驗證失敗時檔案、目前執行圖與既有工作均符合保留規則。
- 改圖編譯或排程時，以正式 `ComponentManager` 與 job 驗證接點、祖先圖及缺值分支；不要用替身取代待測排程邏輯。
- 改節點生命週期時，涵蓋單來源、群組、部分 prepare 失敗及 close 失敗，核對狀態隔離與資源釋放。
- API 測試可注入可控 analyzer；共用替身只模擬外部資源與輸入。匯入、探索及設定驗證的無副作用要求由 SDK 維護。
- 改公開契約時加讀 [介面修改指引](interfaces.md)；模型行為讀 [推論](inference.md)，媒體與緩衝讀 [播放](playback.md)。

## 來源接入與鏡頭探測

[來源 API](../../../../backend/src/server/api/sources.py) 將請求交給 [WorkbenchService](../../../../backend/src/server/services/workbench.py)。服務先驗證名稱與裝置／URI，再由 [camera_probe](../../../../backend/src/server/input/camera_probe.py) 嘗試開啟鏡頭和讀取首幀。只有成功時才由 [SourceStore](../../../../backend/src/server/services/sources/catalog.py) 保存來源描述。查詢來源清單不開鏡頭。

探測以專案 Python 的 `-I` 模式在有期限的無視窗程序中執行。成功與失敗都要釋放 capture，首幀只供檢查。往後的擷取狀態由各工作回報。修改時以[鏡頭探測測試](../../../../backend/tests/test_camera_probe.py)核對開啟與讀取失敗、資源釋放、子程序參數及驅動程式逾時。實體裝置與網路連線可另作整合驗證。

刪除來源時，workbench 先檢查使用中的工作及媒體租用。已成功加入的鏡頭若出現疊框錯位，依[播放指引](playback.md)檢查時鐘、metadata 與解碼器。測試命令見[開發檢查](operations.md#開發檢查)。
