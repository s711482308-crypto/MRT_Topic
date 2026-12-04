
# MRT 後端

模組及交易以 [架構邊界](architecture.md) 為準，工作交互見 [生命週期](runtime-lifecycle.md)，節點擴充介面見 [SDK](node-sdk.md)。

- 改應用操作時，沿 API 與領域服務追蹤呼叫，跨服務交易由 workbench 協調；避免為單純查詢／停止新增轉發層。驗證失敗時檔案、目前執行圖與既有工作均符合保留規則。
- 改圖編譯或排程時，以正式 `ComponentManager` 與 job 驗證接點、祖先圖及缺值分支；不要用替身取代待測排程邏輯。
- 改節點生命週期時，涵蓋單來源、群組、部分 prepare 失敗及 close 失敗，核對狀態隔離與資源釋放。
- API 測試可注入可控 analyzer；共用替身只模擬外部資源與輸入。匯入、探索及設定驗證的無副作用要求由 SDK 維護。
- 改公開契約時加讀 [介面修改指引](interfaces.md)；模型行為讀 [推論](inference.md)，媒體與緩衝讀 [播放](playback.md)。

## 來源接入與鏡頭探測

新增來源與鏡頭連接屬於後端來源流程。由 [來源 API](../../../../backend/src/server/api/sources.py) 接收請求，[WorkbenchService](../../../../backend/src/server/services/workbench.py) 先驗證名稱與裝置／URI，再呼叫 [camera_probe](../../../../backend/src/server/input/camera_probe.py)；確認能開啟並讀取首幀後，才交 [SourceStore](../../../../backend/src/server/services/sources/catalog.py) 保存來源描述。查詢來源清單不應開啟鏡頭，讀取失敗時也不應增加來源記錄。

探測在使用專案 Python `-I` 的隔離程序內進行，沿用既有 deadline 與無視窗設定；成功與失敗都釋放 capture，不保存首幀或啟動分析。修改時先選 [test_camera_probe.py](../../../../backend/tests/test_camera_probe.py)，核對開啟／讀取失敗、釋放時機、子程序參數與卡住的 driver 等受控情境。這些替身回歸不需要啟動真鏡頭；需要驗證實體裝置或網路時，再明確安排相應整合案例。

刪除來源仍由 workbench 檢查使用中工作及媒體租用，不能直接刪來源目錄繞過保護。若問題是「鏡頭已成功加入，但播放影格／疊框錯位」，改沿 [播放指引](playback.md) 的時鐘、metadata 與 decoder 讀取路徑定位；不將它當成新增來源探測問題。單檔命令與擴大回歸的條件見 [操作指引](operations.md#開發檢查)。
