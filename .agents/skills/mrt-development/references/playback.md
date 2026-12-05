# 播放與逐幀對齊

- 影片以解碼器回報的逐幀呈現時間扣除首幀時間。缺值、重複或倒退時按標稱 FPS 補進，播放跳至保留段時依原檔幀序定位，掃描可取消。

- [PlaybackClock](../../../../backend/src/server/media/playback_clock.py) 擁有 deadline、RTP PTS 與遲到重定位；native 維持來源節奏，adaptive 只改呈現排程，不改來源／擷取時間與 Re-ID 時鐘。
- adaptive 以一完整段起播／恢復，依可持續供應平順調速；下一段期限前 ready 不重置時鐘／誤報緩衝，尾段不突然加速。速率計入取得輸入／分析，排除 metadata 發布及 timeline 容量等待，不從生命週期平均 processing_fps 反推。
- 只播完整分析段、保留全部影格；缺段如實緩衝，不靠舊畫面、略幀或無界佇列製造 FPS。預取與 consumer 游標規則見 [生命週期](runtime-lifecycle.md#擷取分析與呈現)。
- 快照的播放模式／倍率變動即使沒有新影格也須推送；前端顯示實測 FPS，不另設播放時鐘，尚無有效量測顯示「—」。
- 視訊與 metadata 用同一 RTP 時鐘／精確影格身分配對，保留回繞語意；缺值立即清框，不用近似時間或系統時間猜配。待配資料有界，用完釋放。
- 來源／頁面切換不停止仍有工作的媒體消費；控制斷線恢復不重建健康 RTC。關閉取消回呼、讀取與重試，忽略舊工作遲到資料。
- decoder 讀取與關閉由同一 worker 依序執行；PeerManager 等 `track.wait_closed()` 才釋放 media 租用。改停止／收尾必讀 [取消與尾幀確認](runtime-lifecycle.md)，涵蓋正常結束、取消及服務關閉。

回歸：[時鐘](../../../../backend/tests/test_playback_clock.py)、[自適應](../../../../backend/tests/test_adaptive_playback.py)、[peer 清理](../../../../backend/tests/test_media_peers.py)。改 RTC／Python 相容讀 [版本回補](rtc-compatibility.md)；多來源整合才讀 [批次驗證](batch-validation.md)。
