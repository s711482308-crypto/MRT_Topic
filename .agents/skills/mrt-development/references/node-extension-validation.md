# 自訂節點擴充驗證

僅在驗證「新增套件毋須改 server／client 核心」時使用；宣告見 [SDK](node-sdk.md)，資料保留見 [生命週期](runtime-lifecycle.md)。

## 準備與基準

選已授權短影片、有效圖及有人物輸出的片段，確認無執行中工作。在記憶體保存原設定位元組／revision／catalog與核心／建置／依賴雜湊，記錄本次套件／工作 ID；建立資源起即設 finally 清理。不保存分析／QA 資料。

## 建立臨時套件

用 FunctionNode／NodeConfig 做 FrameAnalysis 轉接探針；受限參數含預設與雙語文案，實驗填非預設值。演算法複製人物結果加標記，不改上游物件、FrameInput、來源時間、人物 ID、動作／警示／事件；工作內計數透過 metrics 回報，不另存影格。

## 載入、設定與接線

| 驗證 | 必要證據 |
| --- | --- |
| reload | 開著工作台後加套件，POST pipeline/reload 可見新 kind／文案；磁碟設定不變，不重啟／重建核心 |
| Schema | 既有表單產生預設／型別／範圍／翻譯；公開 PUT 用有效 revision／其餘合法圖提交越界值，須 422 指對欄位，409／僅前端攔截不算 |
| 接線／套用 | 探針在 outputs.analysis 祖先，保留原圖的 features、actions 接線與分析端點；合法 PUT 保存後往返一致，reload 本身不換執行圖 |

## 執行與驗收

| 驗證 | 必要證據 |
| --- | --- |
| 執行 | 每交給 executor 的影格恰一次；最終人物與 mrt-clock 都含非預設標記，無人物片段不算通過 |
| 原契約 | local／global ID、動作／警示／事件不改；來源／sequence／來源時間與播放 metadata 精確對齊，核心雜湊不變 |
| 模型擴充 | typed 提供者接既有邏輯，零輸入載入、錯型別拒絕、同工作借同資源，消費者關後提供者只 close 一次 |

## 測後清理

1. 只停止本次工作並等清理；套件仍存在時還原設定。先核對現內容仍是本次版本，再用最新 revision PUT；從未套用且磁碟未變則不 PUT。結果不明先查磁碟，遇他人變更／409 不盲覆寫；無法還原就保留套件並回報。
2. 原圖不再引用探針後，關本次媒體／瀏覽器，只移除本次套件、快取及驗證檔；再 reload，確認磁碟圖／catalog／目錄都已清除。
3. 核對原設定與核心雜湊；正規化位元組差異先查明，不直接寫檔繞交易。既有快照可留舊模組，不強清 sys.modules。

回歸入口：[探索](../../../../backend/tests/test_node_discovery.py)、[執行](../../../../backend/tests/test_component_execution.py)、[套件設定](../../../../backend/tests/test_packaged_settings.py)；命令見 [操作](operations.md)。
