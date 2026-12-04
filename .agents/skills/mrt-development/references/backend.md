# 後端修改

- 沿 API → 服務定位交易擁有者；跨服務操作及鎖序依 [架構](architecture.md)，API 不直接執行演算法。設定失敗不能改磁碟、目前圖或既有工作。
- 改圖編譯／排程時，用真正的 ComponentManager／job 驗證 typed 接點、祖先圖與缺值分支；替身只隔離輸入與外部資源。
- 改節點建立／清理時，核對單來源、group、部分 prepare 失敗與 close 失敗；一項清理失敗不能阻斷其餘資源釋放，scope 依 [生命週期](runtime-lifecycle.md)。
- 契約改動讀 [介面](interfaces.md)；模型／媒體分別讀 [推論](inference.md)／[播放](playback.md)。

## 來源與鏡頭探測

[workbench](../../../../backend/src/server/services/workbench.py) 驗證來源描述 → [camera_probe](../../../../backend/src/server/input/camera_probe.py) 以專案 Python `-I` 隔離讀首幀 → [catalog](../../../../backend/src/server/services/sources/catalog.py) 成功後才保存。失敗不加來源，兩條路徑皆釋放 capture，不保存影格；查清單不能開鏡頭。來源刪除經 workbench 核對使用中與租用，不直接清目錄。

先選 [探測回歸](../../../../backend/tests/test_camera_probe.py)；播放時鐘／疊框錯位走 [播放](playback.md)，不用真鏡頭驗單純探測邏輯。

其他入口：`backend/src/server/{api,services,components,nodes}`。按改動選 [圖執行](../../../../backend/tests/test_component_execution.py)、[批次清理](../../../../backend/tests/test_batch_lifecycle.py)、[設定](../../../../backend/tests/test_pipeline.py)；單檔命令見 [操作](operations.md#開發檢查)。
