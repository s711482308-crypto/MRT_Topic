
# MRT 播放

傳輸、時鐘及資料保留條件見 [生命週期](runtime-lifecycle.md)；模組分工見 [架構邊界](architecture.md)，啟停與媒體消費見 [操作指引](operations.md)。本頁維護播放修改與驗證方法。

- 修改 [PlaybackClock](../../../../backend/src/server/media/playback_clock.py) 時，跑 [時鐘回歸](../../../../backend/tests/test_playback_clock.py) 核對低倍率遲到不連發、正常抖動及 RTP PTS；不能改變來源／擷取時間。
- 改自適應供應速度時，跑 [自適應回歸](../../../../backend/tests/test_adaptive_playback.py) 核對背壓排除及慢推論／尖峰，連同取消與尾幀驗證；不能靠略過影格、無界緩衝或隱藏缺段取得 FPS。
- 改 [PlaybackReader](../../../../backend/src/server/media/playback_reader.py) 時驗證有界預取、循序讀取及關閉順序，不讓解碼阻塞媒體 event loop；游標與租用契約依生命週期。
- 狀態連線短暫中斷時獨立恢復，不重建仍正常的視訊。
- 對齊使用相同 RTP 時鐘及影格身分並保留回繞語意；canvas 只畫目前播放影格的精確匹配資料。缺值立即清框，不能以相近時間或系統時間猜配。
- 待播 metadata 與待配對訊息保持有界；播完即釋放，不累積整部影片。
- 切換來源或頁面不停止仍有工作的媒體消費；關閉時釋放連線、讀取者與回呼，忽略舊工作的遲到資料。
- 改停止與清理時，驗證尾段、讀取者及解碼租用的釋放時機，涵蓋正常結束、取消與服務關閉。
- 改 RTC 依賴、Python 相容範圍或 STUN 回呼時，依 [RTC 相容與交易回歸](rtc-compatibility.md) 核對版本、安裝邊界及升級驗證。
- 超過四來源或影片／鏡頭混合的播放整合驗證，依 [批次驗證流程](batch-validation.md) 執行；命令沿用操作指引。
