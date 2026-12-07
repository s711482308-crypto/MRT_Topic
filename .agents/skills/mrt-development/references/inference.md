# 模型與時序推論

## 接線與時鐘

- 目前人員、物品與模型的接線見[流程設定](../../../../assets/backend/pipeline.json)。人物分支使用 `rtmdet_person_model` 的 `rtmdet-m-person.onnx`，偵測節點以 0.30 信心門檻輸出人物框，武器分支使用 `best.pt` 的 `gun`、`heavy-weapon`、`knife` 三類，`weapon_detect.config.confidence` 預設 0.25。持有人節點的 `objects` 接同影格偵測，省略時沿用 `PersonTracks.objects`。動作節點接受 `PersonTracks` 或 `FrameAnalysis`。警示節點的 `actions` 可省略，接上後按同影格本地 ID 合併。跨來源 ID 只作候選身分。
- 完整模式以 FIFO 處理收到的影格及排定片段。只有 `latest` 可捨棄待處理的舊工作，輕量位置更新可繼續。提交時固定影格與來源時間，遲到的偵測須有有效光流歷史才能套用。工作與背壓見[生命週期](runtime-lifecycle.md)。
- 模型生命週期由提供者管理，演算法維護逐幀狀態。更換模型或策略時核對 [SDK 接點](node-sdk.md#模型與邏輯接點)。
- 人物與物品分支共用 `object_detection` 的 typed 接點，只有選取人物標籤的分支公告 `person_detection`。當幀物品與持有人標記各自提供證據，組合警示由 `threat_events` 負責。

## 人物追蹤與補框

- [IoU 追蹤](../../../../nodes/iou_tracking/iou.py)使用近期軌跡預測移動方向。多人交會時以總 IoU 選擇一對一配對。新 ID 的信心門檻為 0.40，低分一般框只可接續 0.4 秒內的空閒 ID，IoU 須達 max(minimum_iou, 0.40)。續接框只沿用有效的同源綁定。以 `backend/.venv/Scripts/python.exe -B backend/tools/evaluate_tracking.py` 核對匹配、換號、接錯及誤框。
- `local_ids` 在同一影格接收幾何追蹤與既有 OSNet 全身特徵。兩人近期靠近且各有至少兩次清楚的一般觀測時，使用外觀證據校正交會或短暫遮擋後的本地 ID。保留當幀所有框、順序及信心，並同步改用校正後 ID 傳遞全身與軀幹向量。持有人與動作節點接 `local_ids.tracks`，跨鏡頭節點接 `local_ids.features`。
- [倒地補框](../../../../nodes/object_detection/fall_recovery.py)在完整模式確認下墜後，旋轉預期區域並呼叫模型的批次介面。一般框優先，補框只接回單一尚未配對的近期 ID，不延長一般觀測或 Re-ID 綁定，也不更新特徵。
- 修改後核對[光流](../../../../backend/tests/test_motion.py)、[倒地補框](../../../../backend/tests/test_yolo.py)與[本地追蹤](../../../../backend/tests/test_analysis.py)。

## 動作取樣與補判

- STDET 以 ONNX Runtime 執行。前處理、取樣間距、支援的補判和 CPU 選項見[部署設定](../../../../nodes/onnx_action/resources/stdet.config.json)及[訓練設定](../../../../nodes/onnx_action/resources/training-config.txt)。時序依訓練尺度，獨立於影片 FPS 與播放速度。
- 片頭可重複首幀補齊；提前評估須有真實取樣支持。暖機僅發布正向結果，首個完整視窗清除片頭快取。缺幀、時間倒退或尺寸改變後重新累積完整視窗。
- 支援時序池化時優先用參考影格的實測框。缺框才從同一 ID 的連續觀測選框，`action_timestamp` 取實測框的來源時間。近期框、聯合框、上身框及倒地補判的必要觀測、同類門檻與限次見[辨識器](../../../../nodes/onnx_action/recognizer.py)。
- 補跑維持原定期時點，同視窗與 RoI 重用結果。正向補判保留原有打鬥結果；缺分數、失敗或超過 TTL 時維持未知。完整與非同步排程分別驗[動作回歸](../../../../backend/tests/test_actions.py)及[非同步回歸](../../../../backend/tests/test_action_async.py)。

## Re-ID

- 已知批次的本地綁定依各來源自己的觀測時間到期，群組特徵依最慢未結束來源進度回收。來源結束退出計算，停滯仍受 gallery／綁定容量上限約束。
- 以授權留出影格與人工標註執行 `backend/.venv/Scripts/python.exe -B backend/tools/evaluate_reid.py <清單.json>`，在終端核對誤合併、拆分及無配對。格式與分母見[場域驗收](../../../../docs/skills/mrt-development/references/inference.md#用授權影格驗收跨來源-id)。

- 前處理、模型簽章與候選身分限制見[模型說明](../../../../nodes/onnx_reid/resources/README.md)。不同來源獨立累積特徵，連續觀測支持同一候選且通過雙向歧義檢查才更新群組 ID。只有當前及後續結果反映合併。
- 已知單來源只編碼全身。舊本地綁定到期、新軌跡於舊軌跡最後觀測後出現時，可用重複全身觀測接回群組 ID。多來源或來源數未知時依設定提供軀幹特徵。軀幹補證須與全身選中同一候選並通過較嚴格的歧義門檻。[關聯回歸](../../../../backend/tests/test_multicamera.py)
