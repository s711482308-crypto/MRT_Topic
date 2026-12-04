# 架構與交互邊界

僅在改模組責任、交易或圖編排時讀取。

## 責任與依賴

- `backend/server.py`、`backend/src/app`、`server/app.py` 組合服務；`server/api` 適配傳輸，不執行演算法。
- `services/workbench.py` 協調來源啟動／刪除／套用設定的交易與鎖序；單純查詢／停止直接交 RunManager。`services/pipeline.py` 擁有 revision、驗證與原子保存。
- `services/runs` 擁有工作狀態與有界時間軸；`components` 編譯／執行 typed 圖並反向清理；`nodes` 只提供 SDK／探索，不匯入 `nodes.<package>`。
- 具體演算法與資源留在 `nodes/<package>`，套件只交換公開契約；底層不依賴 HTTP 請求型別。
- `input` 擁有擷取、解碼、原始片段與租用；`media` 擁有播放、Peer、精確 metadata，不執行推論。前端狀態歸屬見 [前端](frontend.md)。

## 鏡頭連接與加入

[來源 API](../../../../backend/src/server/api/sources.py) 經 workbench 驗證描述，再由 [camera_probe](../../../../backend/src/server/input/camera_probe.py) 以專案 Python `-I` 隔離程序讀取首幀。成功才保存 catalog；失敗清單不變。兩條路徑都釋放 capture，不分析／保存影格；查來源清單不能開鏡頭。

## 設定與目錄交易

- GET 保留未知／無效草稿供修復，不寫檔、不建模型。revision 取自磁碟原設定，不能依顯示正規化結果計算。
- PUT 在 admission 鎖內檢查沒有執行中工作、revision、Schema、資源邊界及整張 DAG；全通過才原子保存／替換後續編譯器。失敗保留原設定、圖及既有結果。
- reload 只更新套件原始碼／語言 catalog；成功套用後的新工作才用新快照，既有工作保留舊快照。上傳不自動套用。

## 圖執行邊界

只建立 `outputs.analysis` 的祖先，每節點每影格最多執行一次；缺值只跳過必要後代，無結果回報未知。輸入／輸出與 provenance 依 [SDK](node-sdk.md)。

## 工作生命週期

改啟停、scope 或資料保留時讀 [生命週期](runtime-lifecycle.md)。

## 擴充時修改哪一層

新策略新增節點套件／Schema／typed 接點，不加核心或前端 kind 分支；新應用操作先定義服務交易，再加 API／client 適配。
