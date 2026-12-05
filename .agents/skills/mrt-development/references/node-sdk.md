# 節點 SDK 與套件擴充

公開入口：[server.nodes](../../../../backend/src/server/nodes/__init__.py)。新增／改節點時讀本頁；資源／文案再讀 [node-assets](node-assets.md)。

## 套件入口與探索

- `node_paths` 探索公開 `.py` 與下一層套件 `__init__.py`；套件用 `__all__` 匯出節點、相對匯入支援檔，kind 唯一。`node_providers` 是選用的 `module:Class`，一般新套件不用登記類別。
- 匯入、探索、設定驗證只建宣告／Schema，不載模型、建 worker、裝依賴或寫檔。同包可匯出模型／邏輯多個 kind，共用一份實體 resources。

## 宣告與運算介面

- 一般用 `FunctionNode`：`kind`、`output_port`、具名 typed `detect`；由參數及回傳型別產生接點，有預設參數可不接。只有有設定才加 `config_type`。
- 不接受缺型別、Any、位置限定、*args／**kwargs 或 async；預設只可用型別符合的不可變純量，浮點有限，不以可變預設跨來源共享狀態。
- 多輸出／特殊適配用 typed `WorkflowNode`；`adapt_input` 多接點接具名 dict，`output_values` 路由可用輸出。缺值只影響必要後代，不重跑演算法。
- `required_input_ports` 控制必要輸入；`required_if_connected_input_ports` 允許不接，但接線後必須有值。保留 SDK execute 的接點／缺值／型別檢查，executor 另驗影格 provenance。
- `capabilities_for(config)` 依有效設定回報能力，預設取類別的 `capabilities`，服務從 analysis 祖先圖彙整。
- 直接呼叫：FunctionNode 用具名 dict，進階 WorkflowNode 用 InputT；外部 typed WorkflowNode 與覆寫 execute(dict) 的舊節點仍相容。

## 節點內部分工

`node.py` 宣告接點並協調，演算法負責計算、狀態與 SDK 結果組裝。`config.py` 定義 Schema，`compat.py` 負責套件既有的純資料轉換。[通用偵測節點](../../../../nodes/object_detection/node.py)呼叫[逐幀演算法](../../../../nodes/object_detection/detector.py)，模型由接線注入。

## 設定與表單

- 設定繼承 `NodeConfig`，拒絕未知欄位、非有限數、隱式型別轉換；預設／限制／UI metadata 僅由 Pydantic 宣告。`null` 與 `[]` 語意不同。
- alias 用於 Schema／JSON／預設／UI 路徑；`self.config`、`resource_fields` 用 Python 名稱。輸入接受兩者，保存輸出 alias；驗證／序列化須同一簡單 alias，拒絕 AliasChoices／AliasPath／分離 alias。
- title_key／description_key／x-option-title-keys 提供文案，舊 enum_labels 保留相容。

## 模型與邏輯接點

- `ModelProviderNode` 零影格輸入，輸出具體 typed model handle；逐幀邏輯明確接 frame／model，不把模型當設定字串或從 Context 隱式取得。handle 介面見 [models.py](../../../../backend/src/server/types/models.py)。
- 模型設定擁有權：rtmdet_person_model 與 yolo_model 各管偵測權重／裝置，action_model 管權重／部署／標籤，reid_model 管權重／部署；邏輯分別管偵測、時序政策、裁切／批次。身分關聯由 embedding_identity 管，不複製權重或政策；部署檔維護 tensor／前處理／執行契約，舊 policy 只供相容 fallback。
- 舊偵測流程改用 `object_detection`，設定放在相應的模型提供者並接上 `model`。YOLO 的 PyTorch 執行緒預算由程序共用，保存設定時移除 `torch_threads`。
- 提供者延遲 create_model，同工作輸出同一資源；部分 prepare 失敗保留已取得模型供 close。close 可重複，關閉後不可重開；消費者先關，提供者後關。

### 借用模型的狀態處理器

`ModelWorker` 只管理自己的處理器：get(model) 首次建立／準備並綁模型身分；失敗不自動重試，已取得 worker 留待 close。關閉後不可 get，同工作不可換模型；value 查詢不初始化，close 不釋放借用模型。參考 [OnnxActionNode](../../../../nodes/onnx_action/node.py)。

### 舊宣告相容

- 只有無顯式 model 接線且含可辨識舊模型／硬體欄位的宣告，才由套件 normalize_legacy 經 [split_model_spec](../../../../backend/src/server/nodes/model_specs.py) 展開；保留原邏輯 ID／資料接線／分析端點，新模型 ID 避開既有 ID。
- 已接 model 不再展開；標準邏輯缺 model 仍是圖錯誤，不暗補模型。新 Schema 拒絕內嵌資源／重複舊欄位，group_settings 拒絕新舊同值重複指定。正規化可重跑、不載模型／寫檔；無效草稿仍留供修復。

## 資料接點與工作契約

- `FrameInput.frame` 原始 BGR 不得就地修改；各結果保留同一 FrameInput，AnalysisResult.timestamp 等於來源時間。根接點只有 frame，Context 只供包內資源與本工作選項，不隱式提供影像／模型。
- `NodeContext.source_count` 是啟動時已知的同時鐘域來源數。自行組合的工作預設為 `None`，表示來源數未知。已知來源名單的批次提供同工作域的 `source_progress`；`observe(source_id, timestamp)` 回傳各活躍來源的進度快照，來源結束後退出。
- workflow 由 id／kind／config／connections 與明確 `outputs.analysis` 組成；`node_id:null` 指根。分析端點須為 FrameAnalysis 且沿實際接線回溯 FrameInput；只有零輸入模型完整不算可執行影格路徑。
- catalog 的 output_ports 提供 `is_analysis`，涵蓋 FrameAnalysis 的子類。編輯器保留明訂的有效端點。
- 模型／時序狀態按工作隔離，source／group 規則見 [生命週期](runtime-lifecycle.md)。

回歸：[宣告](../../../../backend/tests/test_function_node.py)、[SDK](../../../../backend/tests/test_node_sdk.py)、[設定](../../../../backend/tests/test_node_configuration.py)、[模型 worker](../../../../backend/tests/test_model_worker.py)。只在驗證套件擴充時讀 [擴充驗證](node-extension-validation.md)。
