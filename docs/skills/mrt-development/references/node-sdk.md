# 節點 SDK 與套件擴充

公開入口是 [server.nodes](../../../../backend/src/server/nodes/__init__.py)。本頁維護節點宣告、設定、接點及模型介面；套件上傳與文案見 [資源與語言表](node-assets.md)，server／client 分工見 [架構邊界](architecture.md)，工作編排與釋放見 [生命週期](runtime-lifecycle.md)。

## 套件入口與探索

```text
nodes/my_node/
  __init__.py
  node.py
  algorithm.py
  config.py       # 有設定時加入
  locales.json    # 有自訂文案時加入
  resources/      # 有模型或部署資源時加入
```

預設 `node_paths: ["nodes"]` 探索集合中的公開 `.py` 與下一層套件 `__init__.py`。套件入口以 `__all__` 匯出節點，支援檔使用相對匯入；`kind` 必須唯一。`node_providers` 是明確 `module:Class` 匯入的選用入口，一般新增套件不必登記類別。

同一套件可匯出多個節點，例如分開匯出模型提供者及逐幀邏輯；兩者沿用該套件的唯一資源位置，不為不同 kind 複製權重。

以下是可執行的最小資料轉接節點；輸出未知觀測，便於確認接線：

```python
# nodes/my_node/algorithm.py
from server.nodes import AnalysisResult, FrameAnalysis, FrameInput


def analyze(frame: FrameInput) -> FrameAnalysis:
    return FrameAnalysis(frame, AnalysisResult([], [], "unknown", frame.timestamp))
```

```python
# nodes/my_node/node.py
from server.nodes import FrameAnalysis, FrameInput, FunctionNode

from .algorithm import analyze


class MyNode(FunctionNode):
    kind = "my_node"
    output_port = "analysis"

    def detect(self, frame: FrameInput) -> FrameAnalysis:
        return analyze(frame)
```

```python
# nodes/my_node/__init__.py
from .node import MyNode

__all__ = ["MyNode"]
```

匯入、探索與設定驗證只建立宣告與 Schema，不能載入模型、啟動 worker、安裝依賴或寫檔；重載與原始碼快照規則見架構契約。新增套件後的完整操作、驗收與還原順序見 [擴充驗證流程](node-extension-validation.md)。

## 宣告與運算介面

一般邏輯節點使用 `FunctionNode`，只宣告 `kind`、`output_port` 與有型別註解的 `detect`。SDK 從具名參數產生輸入接點，從回傳型別產生單一輸出；有預設值的參數可省略接線。沒有設定時沿用空設定，有設定才加 `config_type`。不必另寫輸入 dataclass、泛型或轉接方法。

多輸入也直接寫成參數，模型由明確接線取得。範例是 [ObjectDetectionNode](../../../../nodes/object_detection/node.py) 的 `frame`／`model`。節點把資料交給 [detector](../../../../nodes/object_detection/detector.py)，演算法回傳 `DetectionBatch`。

參數及回傳須為具體 Python 型別；不接受缺少型別、`Any`、位置限定參數、`*args`、`**kwargs` 或非同步運算。參數預設值限型別相符的不可變純量，浮點數須有限；可變狀態放在節點實體或設定，不能透過函式預設值跨來源共用。宣告在載入時解析，不能在此階段建立模型。資源節點使用 `ModelProviderNode`；多輸出或特殊資料轉接再使用進階的 `WorkflowNode`。

| 宣告／方法 | 契約 |
| --- | --- |
| `FunctionNode` | 以 `detect` 具名參數及回傳型別產生接點；`output_port` 指定單一輸出名稱 |
| `WorkflowNode[InputT, OutputT]` | 推導單次運算的具體 Python 型別；支援間接泛型與明確 `input_type`／`output_type` 覆寫 |
| `ModelProviderNode[ModelT]` | 模型資源節點的共用基底；套件覆寫 `create_model()`，宣告具體 typed 輸出及設定 |
| `ModelWorker(factory, *, prepare=None)` | 邏輯節點組合使用的延遲處理器；借用接線模型，只管理自有 worker 的建立、綁定及釋放 |
| `config_type` | 繼承 `NodeConfig` 的 Pydantic 設定，預設為空設定 |
| `input_ports`／`output_ports` | 具名圖接點；輸入接受型別或型別 tuple，輸出宣告具體型別 |
| `required_input_ports` | 預設全部必要；指定 tuple 可宣告部分可選 |
| `required_if_connected_input_ports` | 可不接線，接線後必須等到有值才執行 |
| `detect(...)` | `FunctionNode` 接收具名參數；進階 `WorkflowNode` 接收單一 typed 輸入，兩者都只執行本節點運算 |
| `adapt_input(data)` | 單接點接收該物件，多接點接收具名 dict，可轉成專屬 typed 輸入 |
| `output_values(output)` | 單輸出自動派送；多輸出覆寫此方法，回傳本次可用的接點映射 |
| `execute(inputs)` | SDK 的圖轉接入口：接點驗證 → 適配 → typed 呼叫 → 路由 |
| `normalize_spec(spec, existing_ids)` | 純資料的相容宣告轉換，回傳節點宣告 list；預設原樣保留，不建立模型或寫檔 |
| `prepare()`／`close()` | 延遲取得資源與釋放資源；close 也需處理部分 prepare 失敗 |
| `metrics()`／`action_status()` | 回傳已計算的執行狀態，不重做推論 |
| `scope` | `source`／`group` 生命週期宣告；隔離、共享及釋放規則見 [生命週期](runtime-lifecycle.md) |
| `capabilities_for(config)` | 回傳有效設定的能力，預設使用類別宣告的 `capabilities`，服務從實際分析祖先圖彙整 |

`execute(inputs)` 保留接點、缺值及型別驗證，再呼叫本節點的 `detect`；圖執行器另外檢查來源影格身分。`FunctionNode` 的直接呼叫使用具名輸入 dict；進階 `WorkflowNode` 的直接呼叫使用其 `InputT`。既有 typed `WorkflowNode` 與覆寫 `execute(dict) -> dict` 的外部節點維持相容。

多接點的內建實作見 [EmbeddingIdentityNode](../../../../nodes/embedding_identity/node.py)。進階 `WorkflowNode` 的多輸出可將一個結果投影為 `analysis`、`tracks` 等接點；省略輸出只影響依賴它的必要後代，不再次執行演算法。

## 節點內部分工

`node.py` 保留宣告及協調：接收具名資料，呼叫套件演算法，回傳演算法已組裝好的 SDK 型別。計算、判斷、狀態更新及結果組裝均留在演算法模組；演算法可獨立呼叫及測試，不必繼承節點或理解整張圖。

| 套件檔案 | 責任 |
| --- | --- |
| `node.py` | 接點、設定類別及生命週期掛接，轉交一次運算並保留來源影格身分 |
| `config.py` | 現行 Pydantic 設定與表單 metadata，不放舊格式轉換 |
| `detector.py`／`recognizer.py`／`encoder.py` 等 | 套件演算法及必要的逐幀狀態，不處理圖排程、HTTP 或 UI |
| `model.py` 與模型提供者 | 模型載入、部署與硬體資源，向邏輯提供 typed handle |
| `compat.py` | 舊設定型別及純資料的 `normalize_legacy`，不建立模型或 worker |

純路由節點可以只有 `node.py`；有運算就委派獨立函式或演算法實例，有狀態時由演算法實例管理。套件入口只匯出節點；新節點沒有舊格式時，不需要 `compat.py` 或正規化方法。

## 設定與表單

所有設定繼承 `NodeConfig`，禁止未知欄位、非有限數及隱式型別轉換。預設值、限制與 UI metadata 只在 Pydantic 類別宣告：

```python
from pydantic import Field
from server.nodes import NodeConfig


class ModelSettings(NodeConfig):
    path: str = Field(default="model.onnx", min_length=1, json_schema_extra={
        "widget": "asset", "asset_kind": "model", "extensions": [".onnx"],
        "title_key": "nodes.my_model.modelPath"})


class LogicSettings(NodeConfig):
    threshold: float = Field(default=0.5, ge=0, le=1,
        json_schema_extra={"title_key": "nodes.my_node.threshold"})
```

模型節點指定 `config_type = ModelSettings`，邏輯節點指定 `config_type = LogicSettings`，各自從 `self.config` 讀取自己的設定；模型物件由接點取得。巢狀物件形成設定群組；字串清單提供逐項編輯，`null` 與 `[]` 依 Schema 保留不同語意。資源選擇、上傳及語言鍵依 [資源與語言表](node-assets.md) 宣告。`description`／`description_key` 提供說明，`x-option-title-keys` 可翻譯列舉值；既有 `enum_labels` 仍可讀取。

使用 `Field(alias=...)` 時，Schema、標準 JSON、預設值與 UI 查詢路徑使用 alias；`self.config` 與 `resource_fields` 使用 Python 屬性名稱。輸入也接受 Python 名稱，保存時統一輸出 alias，避免同一欄位在前後端各有不同路徑。

驗證與序列化必須使用同一個簡單別名；不同的 validation／serialization alias 或 `AliasChoices`／`AliasPath` 會在註冊時拒絕，確保表單輸出的設定能再次讀取。

## 模型與邏輯接點

模型提供者沒有影格輸入，輸出公開的 typed model handle；逐幀邏輯同時接收觀測資料及必要的 `model` 接點。模型不是設定字串，也不從 Context 隱式取得。內建分工如下，詳細欄位及限制以各套件 Schema 為準：

| 模型節點 → handle | 模型設定擁有者 | 下游邏輯設定 |
| --- | --- | --- |
| `yolo_model` → `DetectionModel` | [YoloModelConfig](../../../../nodes/yolo_detection/config.py) 管理權重、輸入尺寸與裝置 | `object_detection` 設定 confidence、labels、motion |
| `rtmdet_person_model` → `DetectionModel` | [RTMDet-m person](../../../../nodes/rtmdet_person/) 管理 ONNX 權重、裝置與 session 執行緒 | `object_detection` 選取 `person`，管理信心門檻、光流與倒地補框 |
| `action_model` → `ActionModel` | [ActionModelConfig](../../../../nodes/onnx_action/config.py)：權重、標籤及部署檔 | `onnx_action`：時序排程、推論間隔、結果期限及判斷參數 |
| `reid_model` → `EmbeddingModel` | [ReIDModelConfig](../../../../nodes/onnx_reid/config.py)：權重、部署及執行緒 | `onnx_reid`：批次及裁切策略；身分關聯仍由 `embedding_identity` 擁有 |

新流程將動作排程與判斷規則保存在邏輯設定，模型部署檔維護 tensor／前處理與執行契約；舊外部部署中的 policy 僅供相容 fallback，不在新部署檔另維護第二份規則。

這些 handle 的公開抽象介面見 [模型介面](../../../../backend/src/server/types/models.py)，可用相同接點替換實作，不能以任意物件或其他模型型別接線。提供者可繼承 [ModelProviderNode](../../../../backend/src/server/nodes/model_provider.py)，以 `create_model()` 提供具體資源，並宣告 config 及 model 輸出接點；每次圖執行輸出已取得的同一模型物件。提供者保留部分 prepare 失敗的模型供清理；close 可重複呼叫，關閉後不能重開模型。自訂完整實作仍可使用 `WorkflowNode[dict, ModelType]`。釋放順序與共用資源生命週期見生命週期文件。

### 借用模型的狀態處理器

需要跨影格狀態的邏輯可組合 [ModelWorker](../../../../backend/src/server/nodes/model_worker.py)，不必再繼承另一種節點。以動作處理器為例，以下分別放在節點初始化、`detect` 與 `close`：

```python
from server.nodes import ModelWorker
from .recognizer import ActionAnalyzer

# __init__：只保存工廠，不建立 worker 或載入模型。
self.worker = ModelWorker(
    lambda model: ActionAnalyzer(model=model, options=self.config.model_dump(exclude_none=True)),
    prepare=lambda action: action.prepare(),
)

# detect：取得本節點綁定模型的同一個處理器，再呼叫其演算法。
action = self.worker.get(model)

# close：只釋放處理器；model 仍由提供者持有及關閉。
self.worker.close()
```

`get(model)` 統一處理首次建立、模型身分檢查及可選的準備步驟。建立或 prepare 失敗後不自動重試，已取得的 worker 留待節點 `close()` 清理。關閉後不能重新取得處理器，同一工作不能改接另一個模型。`value` 只讀取目前已建立的處理器，供 `metrics()`／`action_status()` 查詢，不觸發初始化；完整內建寫法見 [OnnxActionNode](../../../../nodes/onnx_action/node.py)。

零輸入模型節點本身可以完整，但不代表已有可執行的影格分析路徑。`FrameAnalysis` 輸出仍須沿實際接線追溯到 `FrameInput`；client 以 catalog 型別驗證及呈現模型接點，不新增 kind 分支。

### 舊宣告相容

已保存的偵測流程請將 `yolo_detection` 改為 `object_detection`，把模型設定放在對應的模型提供者，並接上 `model`。舊 `yolo_model` 設定請移除 `torch_threads`。舊 `onnx_action`、`onnx_reid` 宣告含可辨識的模型設定且未接 model 時，由各套件 `compat.py` 透過 SDK [split_model_spec](../../../../backend/src/server/nodes/model_specs.py) 展開為模型節點及邏輯節點。原邏輯 ID、既有資料接線及分析端點保留。新增模型 ID 會避開既有 ID，`model` 接到新增的提供者。標準邏輯設定缺少 model 接線時由圖驗證回報。

已有顯式 model 接線時不再展開；新的標準邏輯 Schema 不接受內嵌模型資源或重複的舊欄位，不能讓兩份模型設定互相覆寫。舊欄位分組仍用 `NodeConfig.group_settings` 拒絕同一值的新舊重複指定。正規化可重複執行且不載入模型、不寫原檔；無效草稿保留供修復，正式驗證仍拒絕錯誤，保存交易見架構契約。

## 資料接點與工作契約

| 公開型別 | 內容 |
| --- | --- |
| `FrameInput` | 原始 BGR 影格、來源 ID／時間、索引、擷取時間與群組 ID |
| `DetectionBatch` | 同一 frame 與 Detection 清單 |
| `PersonTracks` | 同一 frame、人物 local ID／框與物品 |
| `PersonFeatures` | 同一 frame、local ID 對應向量、模型／前處理簽章與狀態 |
| `FrameAnalysis` | 同一 frame 與 `AnalysisResult` |
| `DetectionModel`／`ActionModel`／`EmbeddingModel` | 工作內的模型資源接點，不包含本次影格觀測，也不傳到 client |

`frame.frame` 不可就地修改；所有下游保留原 `FrameInput`，`AnalysisResult.timestamp` 必須等於來源時間。根接點只有 `frame`，不從 Context 隱式取得影像。

流程設定的每個節點有 `id`、`kind`、`config` 與 `connections`，例如：

```json
{
  "nodes": [{"id": "inspect", "kind": "my_node", "config": {},
    "connections": {"frame": {"node_id": null, "port": "frame"}}}],
  "outputs": {"analysis": {"node_id": "inspect", "port": "analysis"}}
}
```

此物件放在 [pipeline.json](../../../../assets/backend/pipeline.json) 的 `workflow`。`node_id: null` 指根來源，其他值引用上游節點 ID。分析端點須產出 `FrameAnalysis` 或其子類，且能經接線回溯影格來源。catalog 的 `output_ports[].is_analysis` 由後端依型別判定。UI 保留明訂的 `outputs.analysis`，允許切換到有效的上游分析端點。未指定端點時，可在套用時以唯一完整末端補上。

已知來源名單的批次還會向節點提供 `NodeContext.source_progress`。呼叫 `observe(source_id, timestamp)` 取得同時鐘域活躍來源的最新觀測時間副本，尚未送入首幀的來源進度為負無窮大。工作管理器會在來源結束後將它移出。由節點根據這份快照決定本地或跨來源狀態的到期時間；未提供來源名單時此欄位為 `None`。

`NodeContext` 提供包內資源解析及本次工作的 `confidence`、`frame_stride`、`device`、`source_count`。`source_count` 是啟動時已知的同時鐘域來源數，自行組合的工作預設為 `None`，表示來源數未知。模型及時序狀態留在本工作擁有的演算法／資源實例，不能跨工作保存。演算法入口見[通用偵測](../../../../nodes/object_detection/detector.py)、[動作辨識](../../../../nodes/onnx_action/recognizer.py)及 [Re-ID](../../../../nodes/onnx_reid/encoder.py)。Re-ID 權重、前處理簽章與替換注意事項見[模型說明](../../../../nodes/onnx_reid/resources/README.md)。
