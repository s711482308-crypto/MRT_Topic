# 模型與時序推論

- 預設完整模式 FIFO 處理所有收到的影格／排定片段，擷取與重模型分開；不能靠清空或略幀提升 FPS。僅明確 `latest` 才用 bounded-latest，輕量位置更新不等重模型。
- 提交時固定影格快照與來源時間；時序採樣符合訓練尺度，不隨來源 FPS／播放速度改寫。遲到 detections 用光流歷史對齊當前影格；不足、失效或超時就不套用。
- 暖機、無結果或失敗保持未知；追蹤／判斷按 TTL 到期，不借舊結果。模型與逐幀狀態依 [SDK](node-sdk.md#模型與邏輯接點) 分開；改策略不重建模型。
- ViT ONNX 直接使用 ONNX Runtime，不引入 MMAction；YOLO 初始用預訓練權重，COCO 類別不代表完整武器偵測。
- Re-ID 核對前處理、有效向量、模型簽章與觀測時鐘；能執行不代表跨視角準確率已驗證，候選 ID 依關聯範圍解讀。

契約來源：[流程設定](../../../../assets/backend/pipeline.json)、[動作部署](../../../../nodes/onnx_action/resources/stdet.config.json)、[訓練設定](../../../../nodes/onnx_action/resources/training-config.txt)、[Re-ID 說明](../../../../nodes/onnx_reid/resources/README.md)。改工作編排／背壓再讀 [生命週期](runtime-lifecycle.md)。
