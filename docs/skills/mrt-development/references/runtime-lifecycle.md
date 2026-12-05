# 工作、播放與資料生命週期

本文件維護批次入口、source／group 狀態、媒體傳輸、時鐘與資料保留的跨層契約。模組依賴及設定交易見 [架構與交互邊界](architecture.md)，節點宣告見 [節點 SDK](node-sdk.md)；操作及驗證分別見 [操作指引](operations.md) 與 [批次驗證](batch-validation.md)。

## 分析批次

工作台以同一批次入口啟動勾選來源；完整請求型別及錯誤仍由 [API](../../../../backend/src/server/api/runs.py) 與 [requests.py](../../../../backend/src/server/types/requests.py) 維護。

| 入口 | 契約 |
| --- | --- |
| `POST /api/runs/batch` | 接受一或多個不重複的 `source_ids`，啟動全部指定來源，可混合影片及鏡頭 |
| `GET /api/runs/batch/current` | 回傳目前批次的 `id` 與各來源 `runs` 快照 |
| `POST /api/runs/batch/stop` | 取消本批所有來源的分析及播放並停止鏡頭擷取，無當前批次時回 `batch_not_found` |
| `POST /api/runs/{run_id}/offer` | 建立個別來源的播放連線 |

批次取消會讓鏡頭同時停止擷取及逐幀分析，影片則取消後續分析。仍在執行的工作先進入 `stopping`；終態仍須等待已開始、無法中途切斷的單次 prepare／推論／native read 及資源清理完成，但不繼續消化原始輸入 backlog。未分析或未播放的鏡頭原始輸入依資料保留規則保存，不能以原始檔案歸零判定取消是否成功。

本批每個 run 都標記 `playback_cancelled`，包括分析已完成但仍在播放的工作，快照的 `playback_ready` 因此為 false；已完成的分析狀態不倒退成 `stopping`。媒體服務拒絕這些工作的新 offer、prime 及後續影格，關閉既有 peer，仍等 decoder 關閉後才釋放 media 租用。Client 以此取消狀態結束播放，重新整理或切換頁面也不能重連舊工作。

## 工作與狀態擁有權

每次啟動建立新的工作狀態。`AnalysisBatch` 依 `source.kind` 分別建立 job；同一批次混合影片與鏡頭時，兩類來源使用不同的 `tracking_group_id`，Re-ID gallery 不混用兩種時鐘。批次 `id` 控制整批工作，關聯範圍由各 run 的 `tracking_group_id` 表示。

同一 job 中每個來源擁有自己的 `source` 節點、模型與時序狀態；只有該 job 的 `group` 節點共用，呼叫以鎖序列化。Scope 控制狀態生命週期，型別相容的接線方向不受 scope 限制。

模型提供者擁有 session 與部署資源，逐幀演算法只借用顯式接線的 handle，並擁有自己的光流、裁切、採樣及判斷狀態。模型資源不透過工作快照或傳輸序列化；提供者與處理器的建立／關閉介面統一見 [SDK](node-sdk.md#模型與邏輯接點)。

來源圖依相反依賴順序清理，先結束消費模型的邏輯及其 worker，再關閉模型提供者；邏輯節點不能釋放借用的模型。接點型別、設定分工及舊宣告轉換統一見 [節點 SDK](node-sdk.md)。

追蹤器只維護來源 local ID 與位置歷史；持有人標記及其 TTL 由 `holder_association` 擁有，警示與事件由 `threat_events` 擁有。

影格資料及不可變條件由 [節點 SDK](node-sdk.md) 定義，執行器檢查接點型別及 provenance。關聯時鐘由 `FrameInput.observed_at` 取得：鏡頭使用原始擷取時間，影片使用來源時間、各自零點共同起算，目前不自動估計影片偏移。

一個來源結束時先釋放它的 source 節點；同一 job 的最後來源結束才釋放其 group 節點及 gallery。部分建立或 prepare 失敗也需釋放已取得資源，某個 close 失敗不能阻止其他清理。不同工作不共用可變模型或 local bindings。

## 擷取、分析與呈現

```mermaid
sequenceDiagram
  participant C as Client
  participant S as Workbench / RunManager
  participant N as Job / Nodes
  participant T as AnalysisTimeline
  participant M as Media
  C->>S: 啟動勾選來源的分析批次
  S->>N: 按來源類型建立 job 與每來源 analyzer
  par 逐幀分析
    loop 每個原始來源影格
      S->>N: FrameInput
      N-->>S: 同影格分析結果
      S->>T: 逐幀 metadata，完整段放行
    end
  and 媒體消費
    C->>M: WebRTC offer + mrt-clock
    M->>S: 取得來源媒體租用
    M->>T: 查詢保留的可播放起點
    M-->>C: 首幀原始視訊 + 精確 metadata
    C-->>M: 首幀呈現確認
    M->>T: 註冊播放讀取者並更新消費游標
    loop 後續完整分析影格
      M-->>C: 原始視訊 + 精確 metadata
      M->>T: 更新消費游標，釋放用完片段
    end
  end
```

影片解碼與分析並行，以有界 FIFO 佇列交接。預設 `input.queue_capacity` 為 1，佇列中最多保留一幀，解碼器另可持有一幀等待入列。這會限制較長的推論期間累積的已解碼影格，同時保留完整模式的逐幀順序和來源時間。鏡頭擷取獨立寫入原始片段及時間索引，分析端依序讀取。完整模式與 `latest` 的取樣、遲到觀測及補償規則由 [推論修改指引](inference.md) 維護。

媒體讀取者的消費游標控制片段釋放；未消費時會形成背壓。分段排程、時鐘配對及連線維護由 [播放修改指引](playback.md) 維護。

`playback.pacing` 支援 `native` 與 `adaptive`；省略時的相容預設及合法參數以 [Settings](../../../../backend/src/server/core/config.py) 為準，實際模式取自本次流程設定。兩者都只播放完整分析片段並保留全部影格：native 維持來源節奏及設定的預緩衝；adaptive 以一個完整段起播或恢復，再依可持續供應速度平順調整播放，減少先原速播完再長時間等段的循環。下一段在預定呈現期限前完成時不重置時鐘或標記緩衝；逾期仍未就緒則如實等待，不能用舊畫面或不匹配結果假裝持續分析。

倍率由 `AnalysisThroughput` 的有界供應速率估計供給 [PlaybackClock](../../../../backend/src/server/media/playback_clock.py)：計入取得輸入及執行分析的實際耗時，排除 metadata 發布與 timeline 容量等待，不從生命週期平均 `processing_fps` 反推。時鐘模組擁有 deadline、遲到重定位及 RTP PTS，媒體 track 只適配本次 run 的速率與讀取流程。快照的 `playback_pacing` 與有效 `playback_rate` 提供模式及相對來源的播放倍率，狀態串流即使沒有新影格也會推送倍率變動；client 顯示模式與實測 FPS，不自行設定另一個播放時鐘。自適應排程只調整呈現時間與對應 RTP PTS，`source_timestamp`、`analysis_timestamp`、鏡頭擷取時間及 Re-ID 時鐘保持原意，尾段不因分析結束而突然加速。

首幀 ACK 前只保留 primed 首幀，不預取後續影格；ACK 後只對已有完整 metadata 的影格做有界預取，上限由 `PlaybackReader` 的程式常數維護。預取不代表已消費，由 `BufferedVideoTrack` 把影格交給播放傳輸時才推進消費游標。解碼讀取與 reader 關閉在同一 worker 依序完成，`PeerManager` 等待 `track.wait_closed()` 後才釋放來源的 media 租用，避免未完成的解碼仍使用原始片段時來源已可刪除。

正常播完時，`mrt-clock` 的 `playback-ended` 攜帶該 peer 最後一幀的 `sequence` 與 `pts`。Client 等有效 RTP 呈現時鐘與同一筆精確 metadata 都匹配，更新畫面後回傳 `final-frame-presented`（相同 `sequence`／`pts`），再關閉播放。沒有送出影格時，兩個欄位明確為 `null`，Client 直接結束播放。兩端保留有界等待，逾時或取消仍清理資源。清理中的 peer 工作由媒體管理器持有，重複釋放共用同一項工作，服務關閉也等待尚未完成的 decoder／peer 清理。

## 控制狀態與同步

| 通道 | 資料與用途 |
| --- | --- |
| HTTP | 使用者來源／設定操作、啟停工作、必要資源載入及 WebRTC signaling；狀態查詢介面保留供其他呼叫端使用 |
| WebSocket `/api/updates` | 工作台共用的能力、來源、目前批次及設定 revision，首次完整同步，之後只推送變更 |
| WebRTC video | 原始視訊，不內嵌標註 |
| `mrt-clock` DataChannel | 同影格 metadata、播放時鐘與控制訊息 |

完整路由與請求型別分別見 [API](../../../../backend/src/server/api) 與 [requests.py](../../../../backend/src/server/types/requests.py)。

工作台沒有固定 HTTP 狀態輪詢。共用控制連線在重連時重新取得權威快照；必要操作完成後，以帶 `request_id` 的 `resync`／快照回覆確認新狀態，避免遲到更新覆蓋啟停結果。同一輪同步需求合併，控制連線故障才退避重連；頁面關閉時取消連線與重試，控制恢復不重建健康的媒體。RTC 故障重試由媒體自己有界排程，不依賴狀態輪詢觸發。

Server 的觀察者共用有界最新快照，沒有變更就不傳送應用訊息；慢連線合併中間進度，不堆積傳送佇列。這只合併控制狀態，逐幀視訊與精確 metadata 仍依原契約傳送。設定 revision 與 GET／PUT 的版本一致，只有檔案變動才重新讀取計算；client 僅在 revision 改變且編輯器可見、沒有未存草稿時載入新文件，隱藏時延後、草稿保留供使用者處理。

## 資料保存與清理

鏡頭在每次讀取新影格前量測暫存所在磁碟。可用空間降至 `input.camera_reserve_mb`（預設 512 MiB，可設正整數）時停止新擷取，封存最後一段，讓已收到的輸入正常分析與播放。若開始即達門檻，工作回報 `spool_low_space`。多程序共用磁碟時，其他寫入仍可能先耗盡空間，實際寫滿會回報 `spool_disk_full`。

鏡頭工作快照的 `camera_storage` 提供已封存且待釋放片段的位元組數、最新封存時間與分析進度的秒差、擷取時量測的剩餘位元組數，以及是否因預留門檻而停止。尚在寫入的片段會在封存後計入。工作台每路鏡頭顯示這些值。

| 資料 | 擁有者與位置 | 釋放規則 |
| --- | --- | --- |
| 服務設定 | `assets/backend/pipeline.json` | 成功套用時原子更新 |
| 已上傳來源與來源描述 | `assets/backend/sources` | 由來源服務管理，使用中不能刪除 |
| 模型、部署、標籤與上傳資源 | `nodes/<package>/resources` | 隨節點封裝，上傳以唯一位置新增 |
| 原始鏡頭片段與擷取時間索引 | `assets/backend/input-cache` | 已分析、所有播放讀取者用完且解碼器釋放後清除 |
| 分析 metadata、特徵、gallery、事件與分數 | 工作與節點記憶體 | 播放消費或工作生命週期結束時釋放，不保存／匯出 |
| 前端建置資產 | `assets/frontend/dist` | 由前端建置重新產生 |

驗證過程也遵循此邊界，不保存或匯出分析資料、標註影片及 QA 結果。異常或關閉服務可取消等待，但保留尚未用完的鏡頭原始暫存；服務關閉先結束 media peers，再等待工作與模型清理。正常停止操作見 [操作指引](operations.md)。
