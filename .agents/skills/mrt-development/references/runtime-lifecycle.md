# 工作、播放與資料生命週期

改啟停、scope、同步或保留條件時讀取；入口型別見 [runs API](../../../../backend/src/server/api/runs.py) 與 [requests](../../../../backend/src/server/types/requests.py)。

## 分析批次與相容入口

- 工作台用 `POST /api/runs/batch` 啟動勾選 ID，`GET /api/runs/batch/current` 同步，`POST /api/runs/batch/stop` 取消。可混合影片／鏡頭，無舊 group 數量／同類型／multicamera 能力限制。
- 批次取消停止後續分析、播放及鏡頭擷取，不消化 backlog；終態仍等已開始而不可中斷的 prepare／推論／native read 與清理完成。
- 每路標記 `playback_cancelled`、`playback_ready=false`，含分析已完成但未播完者；完成分析狀態不倒退。拒絕新 offer／prime／影格，關閉既有 peer，client 不可重連取消工作。
- 相容單來源／group stop 對鏡頭保留 finish：停止擷取後分析並播放收到的尾段；影片仍取消。舊 group 的來源限制仍有效，不能套到 batch。

## 工作與狀態擁有權

- 每次啟動新工作；source 節點／模型／時序狀態各來源獨立，group 節點只在同一 job 共用並鎖定呼叫。末路來源結束才關 group／gallery；不跨工作共用可變模型或 bindings。scope 只決定共享／釋放，不限制型別相容接線方向。
- 混合批次依來源類型分 job／`tracking_group_id`／gallery。`FrameInput.observed_at`：鏡頭為原始擷取時間，影片各自來源時間從零開始，不猜影片偏移。local ID 不是跨 scope 身分。
- 消費者／worker 先關、模型提供者後關；借用端不釋放模型。部分 prepare 或 close 失敗仍清理其餘資源。模型 handle 不序列化到快照／client。
- 追蹤器只管 local ID／位置；持有人 TTL 由 holder_association、事件由 threat_events 擁有。

## 擷取、分析與呈現

- 影片用有界佇列；鏡頭獨立保存原始片段／時間索引，分析依序讀。消費不足形成正常背壓；模式與時鐘限制見 [播放](playback.md)。
- 首幀 ACK 前只保留 primed 首幀，不預取；ACK 後按實際保留起點註冊讀取者，僅有完整 metadata 才有界預取。傳輸交出影格才推進消費游標，預取不算已用完。
- 原生播完的 `playback-ended` 帶最後 `sequence/pts`；client 等精確 metadata 與有效 RTP 呈現回呼都匹配，更新畫面後回 `final-frame-presented`，才關播放。不以固定延遲替代；有界逾時／取消仍清理。舊 server 無尾幀標記保留原短暫相容收尾。
- 清理中的 peer 工作仍由管理器持有；重複釋放共用同一 cleanup，shutdown 等 decoder／peer 完成再釋放來源租用。

## 控制狀態與同步

- HTTP 用於命令、資源及 signaling；工作台共用一條 `/api/updates`，首次／重連完整快照，之後只推變更；不用固定 HTTP 狀態輪詢或每路控制 WS。
- 命令後以 `request_id` 的 resync／快照確認新狀態，同輪同步合併；控制故障退避恢復，不重建健康媒體。關頁取消連線／重試，RTC 自有有界重試。
- server 觀察者只保留有界最新快照，慢端合併進度；逐幀視訊／metadata 不合併。revision 同 GET／PUT，檔案變動才重算；前端可見且無草稿才載入新版本，隱藏延後。

## 資料保存與清理

| 資料 | 規則 |
| --- | --- |
| pipeline 設定 | 只在有效套用時原子更新 |
| 上傳來源／描述 | 來源服務擁有，使用中不可刪 |
| 模型／部署／標籤 | 封裝於套件 resources，上傳唯一新增 |
| 鏡頭原始片段／擷取索引 | 已分析、所有讀取者用完且 decoder 釋放後才刪 |
| metadata／特徵／gallery／事件／分數 | 有界工作記憶體，消費或生命週期結束釋放，不保存／匯出 |

驗證同樣不保存分析資料、標註影片及 QA 結果。取消／異常／shutdown 保留未用原始鏡頭輸入；服務先結束 media peers 再等工作與模型清理。完整 finish 播完才要求原始片段歸零，不能用歸零判定批次取消成功。
