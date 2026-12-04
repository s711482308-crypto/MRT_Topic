# 多來源與混合批次驗證

僅在驗證超過四路、影片／鏡頭混合、跨分頁或完整媒體清理時讀取；停止與保留依 [生命週期](runtime-lifecycle.md)。

## 準備隔離環境

- 正式 create_app／ComponentManager／job／模型，隔離 port、runtime_path／pipeline_config 與來源；root 仍指專案，不放寬 node_paths。缺模型／輸入明示未驗證。
- 在記憶體記原設定雜湊、來源與本次服務／工作 ID；只觀測計數、身分、時鐘／弱引用，不加產品驗收 API、不保存分析／QA 結果。建立起配置 finally。
- 來源經公開 API／工作台建立；先驗鏡頭 probe 開啟／首幀失敗不加來源且釋放 capture。無硬體可用影片循環 MJPEG 經正式擷取／編解碼，只能證明該輸入路徑，非實體鏡頭／網路穩定。

## 批次啟停與來源切換

| 案例 | 驗收 |
| --- | --- |
| 六路影片完整播放 | 勾選 ID 與 runs 完全一致；影像可見，全部影格完成 |
| 取消再重啟 | 各路實際處理後取消、worker 結束；下一批 run／job／gallery 全新，無舊回呼／bindings |
| 四影片＋兩鏡頭取消 | 建立鏡頭 backlog，含已分析完未播完影片；全批停止分析／播放／擷取，未用原始輸入保留 |
| 鏡頭 finish | 另用相容入口，完整分析／播放最終捕捉影格，核對尾幀與片段歸零；不可用 batch cancel 代替 |
| 來源／流程頁／背景切換 | 媒體與狀態持續；可見完整播放與背景丟棄統計分開 |
| native／adaptive | 同輸入前後比片段 ready／呈現間隔；慢推論、速率變動、無讀取者背壓、停止重啟仍全影格／精確 metadata，來源／Re-ID 時鐘不改 |

回放端持續送幀直到 capture／worker 停止；EOF 是鏡頭失敗，不能代替停止。native read 可能最後再交一幀；finish 以 producer 最終捕捉數驗收，cancel 不要求捕捉＝分析＝播放。

## 狀態推送、跨分頁與斷線恢復

兩個真實分頁驗純影片及混合批次：只斷 A 的控制 WS，B 正常更新；另驗 A 離線時 B 停止、及 A 離線時自行停止。恢復完整快照後 batch／來源／終態一致，不重啟 job／gallery 或健康 RTC，不重新協商取消工作。健康時每頁一控制 WS、無 HTTP 狀態輪詢，每路一次必要 offer；各頁 RTP 起點與統計獨立。這不等於 UDP／ICE 或實體網路故障已驗證。

## 播放與逐幀對齊

- 完整可見來源的分析／metadata／WebRTC inbound-rtp.framesDecoded 對照實際幀數；sequence 連續、不重複，run／來源／group 不混用，analysis_timestamp＝source_timestamp。
- 只用有效 RTP 精確匹配 metadata.pts，排除首回呼無效 RTP，保留回繞；尾幀必須實際呈現／ACK。呈現回呼可合併，其次數與 getVideoPlaybackQuality 都不是解碼數；關 peer 前取 framesReceived／Dropped／packetsLost 診斷。
- 晚加入僅允許首幀 ACK 的實際保留起點，之後連續；不能猜最後 PTS、借舊框或放寬尾幀。延後 native close 的觀測干預另記，另驗原生清理。
- 取消後跨過 client 既有重試期，處理數不再增／無遲到 offer；重新整理／換頁不連舊媒體，直接 offer 亦拒絕；原分析完成狀態保留。

## Re-ID 與狀態隔離

來源各有 local 狀態；影片／鏡頭 job、group ID、gallery 分離，分別用來源／原始擷取時間，不猜偏移。不同 gallery 同一 global ID 數字不代表同人或準確率已驗證。

## 資源釋放驗收

等 decoder／peer cleanup、解除 observer 強引用、跨 event-loop turn 後 GC；不持影格／結果來驗回收。

| 對象 | 通過條件 |
| --- | --- |
| job／節點／模型 | close 一次，shared／worker／特徵／gallery／bindings 清空，工作／執行緒／input_queue 可回收 |
| 媒體／STUN | tracks／leases／watchers／recovery／cleanup／交易與 retry timer 歸零；累計交易數證明實際走過 STUN，正常活躍 consent 不算洩漏 |
| 完整播放／finish | timeline ready_segments／metadata_bytes／pending_frames 歸零；鏡頭 chunks／read_leases 歸零，released sequence＝最終 captured，片段移除 |
| 批次取消 | capture／worker／decoder 結束，未用磁碟 backlog 保留；最新 run 有界未完成段可留到替換／shutdown，GraphAnalyzer 可保留已關節點 |

觀測錯誤仍委派原 handler，不吞 InvalidStateError；從啟動前至隔離服務 shutdown 後檢查，集合先空不代表背景回呼已退出。改交易讀 [RTC 回歸](rtc-compatibility.md)。

## 測後清理

只停本次工作／服務，finish 持續消費到尾幀；先釋放租用再經來源服務移除本次來源，不繞過使用中保護。未用原始鏡頭片段連同暫存根保留並回報；對照原設定雜湊／來源清單，他人變更不盲還原。

回歸：[批次](../../../../backend/tests/test_batches.py)、[生命週期](../../../../backend/tests/test_batch_lifecycle.py)、[鏡頭片段](../../../../backend/tests/test_camera_spool.py)。fixture 控制捕捉時鐘，不用 sleep／CPU 排程猜片段；命令見 [操作](operations.md)。
