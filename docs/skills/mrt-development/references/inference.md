
# MRT 推論

實際預設值見 [流程設定](../../../../assets/backend/pipeline.json)；動作模型依 [部署契約](../../../../nodes/onnx_action/resources/stdet.config.json) 與 [訓練來源](../../../../nodes/onnx_action/resources/training-config.txt)，Re-ID 依 [模型說明](../../../../nodes/onnx_reid/resources/README.md)。

- 預設完整模式依 FIFO 處理所有已接收影格與排定片段，不能為提升 FPS 清空或略過資料；擷取與重模型分開。背壓及原始輸入保留由 [生命週期](runtime-lifecycle.md) 維護。
- 模型資源與逐幀邏輯依 [節點 SDK](node-sdk.md) 分開；替換模型時驗證 typed model 接點、部署契約及釋放，改光流、裁切或時序策略時不重建模型。
- 只有明確選用 `latest` 時才用 bounded-latest 策略；輕量位置更新不能等待重模型。遲到 detections 必須以光流歷史對齊當前影格；歷史不足、失效或超時便不套用。
- 提交推論時固定影格快照與來源時間；時序取樣沿用訓練尺度，不以待分析來源 FPS 或播放速度改寫。
- 暖機、無結果或失敗保持未知；追蹤與推論狀態按設定 TTL 到期，不借用舊判斷。
- ViT ONNX 直接使用 ONNX Runtime，不引入 MMAction；YOLO 初始使用預訓練權重，COCO 物品類別不代表完整武器偵測。
- 改 Re-ID 時，依模型說明及 manifest 核對前處理、有效向量與模型簽章；數值可執行不代表跨視角準確率已驗證。
- 改跨來源關聯時依生命週期核對觀測時鐘及 local ID；模型限制及候選 ID 的解讀統一見 Re-ID 模型說明。
- 改服務或 job 編排時再搭配 [後端修改指引](backend.md)；改播放、緩衝或媒體釋放時搭配 [播放修改指引](playback.md)。
