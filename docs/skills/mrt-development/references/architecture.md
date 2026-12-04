# 架構與交互邊界

本文件維護模組責任、依賴及設定交易；工作、媒體及資料保留契約見 [生命週期](runtime-lifecycle.md)。[操作指引](operations.md) 說明啟停與工作台，[節點 SDK](node-sdk.md) 說明擴充宣告；欄位預設及驗證限制以程式中的 Pydantic Schema 為準。

## 責任與依賴

| 層與入口 | 擁有的責任 |
| --- | --- |
| `backend/server.py`、`backend/src/app`、`server/app.py` | 環境檢查、應用組合、服務注入及關閉順序 |
| `server/api`、`server/types/requests.py` | HTTP／WebSocket 適配與請求型別；不執行演算法 |
| `server/services/workbench.py` | 來源啟動、刪除與套用設定的跨服務交易及鎖序；單純工作查詢／停止可直接交 RunManager |
| `server/services/pipeline.py` | 設定 revision、驗證及原子保存；不執行分析 |
| `server/services/sources`、`node_assets.py` | 分別管理來源目錄，以及 Schema 宣告的套件資源與上傳 |
| `server/services/runs` | batch admission、依來源類型建立 worker、工作狀態、吞吐估計與有界分析時間軸 |
| `server/components` | 依 typed 接點編譯祖先圖、建立 job／analyzer、執行及反向清理 source／group 節點 |
| `server/nodes` | 公開 SDK、Schema、探索／註冊及原始碼快照；不匯入具體套件 |
| [ModelProviderNode](../../../../backend/src/server/nodes/model_provider.py)、[ModelWorker](../../../../backend/src/server/nodes/model_worker.py) | 分別管理模型資源，以及借用模型的自有處理器；用法及失敗清理依 [SDK](node-sdk.md) |
| `nodes/<package>` | 薄節點、現行設定、獨立演算法、相容轉換及包內資源；只交換公開資料契約 |
| `server/input` | 通用擷取／解碼、鏡頭原始片段與時間索引、分析／播放保留條件及 reader 租用 |
| `server/media` | Peer、原始視訊與精確 metadata、讀取者與清理工作；[PlaybackClock](../../../../backend/src/server/media/playback_clock.py) 獨立維護播放排程，不執行推論 |
| [WorkbenchState](../../../../backend/src/server/services/workbench_state.py)、[api/updates.py](../../../../backend/src/server/api/updates.py) | 共用最新工作台快照及差異推送；不建立圖或執行節點 |
| `frontend/src/app` | 組合 feature、送出分析命令、合併權威狀態及維護共用控制連線 |
| `frontend/src/features/workflow` | 流程草稿、typed 接線及 Schema 表單；畫布組合器協調 [節點拖曳](../../../../frontend/src/features/workflow/presentation/canvas-node-drag.ts)、[接點手勢](../../../../frontend/src/features/workflow/presentation/canvas-port-drag.ts) 與 viewport，編輯器維護復原／重做 |
| `frontend/src/features/sources` | 來源操作與本分頁選取；不擁有分析狀態 |
| `frontend/src/features/monitoring` | RunMediaClient 管理 RTC、metadata／ACK 與故障重試；[VideoPresentation](../../../../frontend/src/features/monitoring/application/video-presentation.ts) 管理呈現回呼／FPS，呈現層管理 overlay 與群組視圖 |
| `frontend/src/shared`、`assets/frontend` | 分別維護跨 feature 的契約／工具，以及共用樣式、主題與 UI 語系 |
| `assets/backend`、`nodes/<package>/resources` | 執行資料與套件部署資源；保存條件依 [生命週期](runtime-lifecycle.md) |

`app` 依賴通用 server，外部節點透過 `server.nodes` SDK 接入；server 不匯入具體 `nodes.<package>`。節點之間只交換公開資料契約，不引用其他套件的私有演算法。底層不依賴 HTTP 請求型別。

前端 feature 擁有自己的領域及呈現型別；只有多個功能使用的傳輸契約留在 shared。shared 不反向依賴 feature。前端領域檢查提供即時提示，後端是設定及分析結果的權威；前端不重做辨識、追蹤或事件判斷。

## 鏡頭連接與加入

新增鏡頭由 workbench 協調：先驗證來源描述，再委派 [input.camera_probe](../../../../backend/src/server/input/camera_probe.py)，以專案 Python `-I` 的無視窗隔離程序確認鏡頭可開啟且能讀取首幀；成功後才交來源服務保存記錄。父／子程序的有限 deadline 及錯誤由 probe 實作維護，不在文件另設數值。

Probe 無論成功或失敗都釋放 capture，不啟動分析或保存影格；失敗回傳可辨識錯誤，來源清單保持不變，client 顯示該次失敗原因。成功只表示探測當下可讀，後續擷取仍依每次工作的輸入狀態處理。

來源服務仍擁有描述驗證與 catalog 保存，input 擁有開啟及讀取資源；讀取來源清單不開啟鏡頭。詳細請求及錯誤以 [來源 API](../../../../backend/src/server/api/sources.py) 與實作為準。

## 設定與目錄交易

1. `GET /api/pipeline` 讀取磁碟設定與目前節點目錄。有效設定正規化成可編輯格式，未知節點或無效值保留供修復；讀取不寫檔，也不建立模型。
2. Client 維持一份草稿。畫布、表單與資源選擇器修改同一份資料；復原歷史包含接線與位置。位置只留在該視圖記憶體。
3. `PUT /api/pipeline` 在 admission 鎖內檢查沒有執行中工作、revision 仍符合磁碟設定，並驗證設定、資源邊界與整張 DAG。
4. 全部檢查成功才原子保存並替換後續工作使用的設定與編譯器。失敗不覆寫原設定；已有播放結果保留其原圖資料。

Revision 依磁碟原設定計算，不能依正規化後的顯示資料猜版本。資源上傳與流程套用是兩項操作，上傳成功不會自動改寫設定。

`POST /api/pipeline/reload` 重新探索套件原始碼及語言表，回傳新目錄，不替換目前執行圖；成功套用後的新工作才採用新快照，既有工作保留原快照。`nodes/loader.py` 維持包內相對匯入與共同型別身分，`nodes/registry.py` 管理探索與 catalog，`nodes/configuration.py` 管理共用的設定／Schema 規則。

## 圖執行邊界

實際圖由 [workflow 設定](../../../../assets/backend/pipeline.json) 決定，不在文件維護第二份預設圖。具名資料接線決定執行順序，設定參數不是接點；只建立 `outputs.analysis` 的祖先，每個節點每影格最多執行一次。缺少必要輸入只跳過依賴它的後代，沒有分析結果時回報未知。

## 工作生命週期

批次與相容入口、source／group 狀態、擷取到呈現的交互，以及記憶體／原始輸入的保留條件，統一見 [工作與媒體生命週期](runtime-lifecycle.md)。

## 擴充時修改哪一層

- 新辨識、追蹤或關聯策略：新增節點套件與設定 Schema，宣告相容接點；不增加核心或前端 kind 分支。
- 新共用資料契約：更新 SDK 公開型別、需要交換該資料的節點及其驗證；私有中間資料留在套件。
- 新應用操作：在服務層定義交易與資源擁有權，再由 HTTP 與 client 適配。
- 新傳輸或 CLI 參數：使用 [介面修改指引](interfaces.md) 核對宣告端、呼叫端、錯誤與相容性。

各層的修改與驗證方法由領域指引維護，入口見 [開發入口](../README.md)。
