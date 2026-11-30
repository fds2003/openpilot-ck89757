# C3 轻量多模型视觉扩展实施规划（A + B + C 全栈路线）

> 硬件边界：Qualcomm Snapdragon 845（QCOM2 / `aarch64`）、`3.6 GB` RAM、Adreno 630 GPU（OpenCL）+ Hexagon DSP  
> 仓库基线：`cp-custo-amap`（`https://github.com/fds2003/openpilot-ck89757.git`）  
> 目标能力：
> - **A**：城市二轮车 / 行人 / 施工锥桶轻量化目标检测与避让
> - **B**：本地前视 ROI 红绿灯状态视觉识别（与高德 `4215` 双源融合）
> - **C**：激活并完善现有 `lane_runner` 车道线识别链路（`UDP 4213 -> amap_navi`）

---

## 1. 架构与工程铁律

1. **单进程多模型复用（省内存红线）**
   - 每个独立 Python + PyCapnp 进程基础 RSS 约 `77–110 MB`。
   - **禁止**为 A / B / C 各自单开守护进程。以现有 [selfdrive/carrot/lane_runner.py](../selfdrive/carrot/lane_runner.py) 为底座，演进为统一的轻量视觉调度进程（`5–10 Hz` 拉取 VisionIPC 最新帧），同一进程内按周期调度 C / A / B 模型推理，节省 `150 MB+` 内存。
2. **算力与帧率隔离**
   - 强制 `OMP_NUM_THREADS=1`（遵循 `launch_env.sh`），限频 `5–10 Hz`，严禁与 `modeld`（20 Hz）及 `controlsd`（100 Hz）抢占主线程与 GPU。
   - 单模型体积控制目标：`< 5–15 MB`（INT8 / FP16），总推理预算 `< 15 ms / 帧`。
3. **影子模式（Shadow Mode）先行 + 安全降级 + 零外部依赖（关键契约）**
   - 每个模型上线初期默认开启 **仅观测/记录（`Shadow Mode`）**，通过 `8089` 日志看板与离线统计验证延时、温控、误报率，确认无异常后再开启控制接入开关。
   - 缺失 `onnxruntime`、模型文件或单帧超时时静默降级，**不得**引发 `process_not_running` 断控。
   - **与 `AmapNavi-Reborn` 完全解耦**：C3 本地视觉感知链路（`lane_runner -> 127.0.0.1:4213 -> amap_navi -> amapNavi`）完全在 C3 本机闭环运行。**即使车机/手机端 `AmapNavi-Reborn` 未开启、断网或未连接，C3 所有主驾控、驾驶监控、本地视觉感知与防死锁起步均不受任何影响。**
4. **严格 TDD 纪律**
   - 所有协议扩展、融合规则、状态机切换与降级逻辑必须先写失败测试（Red），再修改代码（Green），并在 PC 与 C3 双端验证通过。

---

## 2. 分阶段实施路线图

### Stage 1：推理底座与 C3 资源基线探测（已完成实测）
- **实测环境（`192.168.3.243`）**：
  - AGNOS `/usr/local/venv` 为只读分区，已将 `onnxruntime-1.32.0`（aarch64）安装到持久化可写目录 `/data/python_pkgs`（`/data` 剩余 `28 GB`）。
  - 仓库自带 `/data/openpilot/selfdrive/carrot/models/lane.onnx`（13.2 MB，`[1, 3, 416, 416] float32` YOLOv8-seg）。
  - 内存占用：加载 `onnxruntime` + `lane.onnx` 进程 RSS 仅增加 `22.3 MB`（`35.2 -> 57.5 MB`）。
- **推理耗时实测对比（`lane.onnx`）**：
  - `onnxruntime` CPU `1 线程`：`1045.8 ms`（`1.0 FPS`）
  - `onnxruntime` CPU `2 线程`：`552.6 ms`（`1.8 FPS`）
  - `onnxruntime` CPU `4 线程`：`365.2 ms`（`2.7 FPS`）
  - `TinyGrad QCOM`（直接加载未离线编译 ONNX）：首次编译 `56.1 s`，平均 `3092.7 ms`（`0.3 FPS`）
- **基线结论**：
  - `416×416` FP32 YOLOv8-seg 计算量过大，即使 4 线程 CPU 也仅 `2.7 FPS`；后续实时模型必须严格控制在 **`< 1 GFLOPs` + INT8 量化 + 小分辨率（`256×256` / `320×320` 或 `128×128` ROI）**，目标单帧 `10–50 ms`。
  - 现有 `lane.onnx` 若启用，仅适合以 `1–2 Hz` 低频影子/辅助模式运行（`2` 线程不抢主核）。

### Stage 2（优先级 C）：激活 `lane_runner` 车道线链路
- **原因**：[lane_runner.py](../selfdrive/carrot/lane_runner.py)、[lane_runtime.py](../selfdrive/carrot/lane_runtime.py)、[lane_protocol.py](../selfdrive/carrot/lane_protocol.py) 及对应 TDD 测试已存在于仓库，是最快跑通端到端“VisionIPC 取帧 → ONNX 推理 → UDP 4213 → `amap_navi`”的闭环。
- **任务**：
  1. 选型或导出轻量车道线模型 `lane.onnx`（目标 `< 10 MB`）放入 `/data/openpilot/selfdrive/carrot/models/lane.onnx`。
  2. 消除 `selfdrived` 中的 `process_not_running: {'lane_runner'}` 告警，上路影子模式验证国内无标线/虚实线识别表现。
- **验收标准**：`lane_runner` 稳定运行无丢帧，`amapNavi` 正常收到实时车道线状态。

### Stage 3（优先级 A）：二轮车 / 行人 / 锥桶轻量目标检测
- **模型选型**：NanoDet-Plus 或 YOLO11n-INT8（输入 `320×320` 或 `416×416`，裁剪类别仅保留 `person`、`bicycle`、`motorcycle`、`car`、`traffic cone`）。
- **任务**：
  1. 在同一视觉进程内以 `5–10 Hz` 调度检测模型，提取右前方近距（横向 `-0.3 ~ +1.8 m`、纵向 `< 25 m`）二轮车/行人/锥桶坐标。
  2. 先在影子模式对比雷达与模型输出；确认误报可控后，对接 [lane_planner_2.py](../selfdrive/controls/lib/lane_planner_2.py) 旁侧避让（`0.55 m` 平滑偏移）与低速预减速。
- **验收标准**：右前方电瓶车与静止锥桶稳定检出，影子模式下无误触幽灵刹车。

### Stage 4（优先级 B）：本地前视 ROI 红绿灯识别与双源融合
- **模型选型**：轻量红绿灯 ROI 分类/检测小模型（`< 3 MB`，只裁剪画面上方天空/路口区域推理）。
- **任务**：
  1. 输出红 / 绿 / 黄 / 无灯状态与置信度，写入融合状态。
  2. 在 [carrot_functions.py](../selfdrive/carrot/carrot_functions.py) 与高德 `4215` 信号做**双源融合**：高德延迟或断网时由本地视觉加速 `e2eStopped` 绿灯起步；保留防误闯（仅在停止线前且无冲突前车时放行）。
- **验收标准**：高德断联场景下路口绿灯 0.5 秒内识别并平滑触发起步，红灯不误闯。

---

## 3. 待确认的下一步

1. **立即启动 Stage 1**：连接家里 C3（`192.168.3.243`）检查当前 `/usr/local/venv` 下的 Python 架构与 `onnxruntime` wheel 安装可行性及资源基线。
2. 确认 C 阶段 `lane.onnx` 模型来源（已有现成权重，还是由我协助筛选公开轻量开源权重转换导出）。
