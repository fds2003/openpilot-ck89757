# 全盘 Code Review 完善优化方案

- **基线范围**：`ff6f6d5...05f44af`（分支 `cp-custo-amap`，HEAD = `05f44af`，共 27 个文件变更）
- **生成时间**：2026-11-30
- **状态同步**：2026-11-30（当前工作树已落地大部分改动，尚未提交；见「四、状态总览与残留待办」）
- **适用原则**：先方案后代码、根因优先、严格 TDD（Red → Green → Verify）、逐步确认落地

> **状态图例**：✅ 已完成（工作树） · ⚠️ 部分完成（仍有残留） · ⬜ 未开始。
> 原方案行号指向基线 `05f44af`；实现后行号已变化，括号内为当前工作树位置。

---

## 一、总体优先级与分期策略

为兼顾行车安全、设备端稳定性、视觉 Shadow 数据可信度与仓库工程规范，将本次 Code Review 发现的问题划分为 4 个优先级批次，按 **P0 → P1 → P2 → P3** 依次推进：

| 批次 | 主题 | 状态 | 解决的核心风险 | 涉及文件 |
| :--- | :--- | :--- | :--- | :--- |
| **P0** | 行车安全门控 & 检测解码正确性 | ✅ 已完成 | 红灯 `e2eStopped` 误释放闯红灯风险；NanoDet 网格偏移 +0.5 与无 NMS 导致影子数据失真 | `selfdrive/carrot/carrot_functions.py`, `selfdrive/carrot/obstacle_postprocess.py` |
| **P1** | 线程安全、容错隔离与时钟健壮性 | ⚠️ 部分完成 | `amap_navi`/`vision_shadow` 无锁并发写、JSON `null` 丢包、NTP 回拨静默；`lane_runner` 可选模型故障拖垮主车道线与空帧忙等 | `selfdrive/carrot/amap_navi.py`, `selfdrive/carrot/vision_shadow.py`, `selfdrive/carrot/lane_runner.py`, `selfdrive/carrot/lane_protocol.py` |
| **P2** | 视觉能力精度对齐与状态完备性 | ⚠️ 部分完成 | C3 相机内参/等比缩放对齐、类别映射补齐（`car`/`traffic_cone`）；单进程分频调度（检测 vs 车道线）；红绿灯黄灯/左转冲突与主链路预留接口 | `selfdrive/carrot/obstacle_postprocess.py`, `selfdrive/carrot/lane_runner.py`, `selfdrive/carrot/traffic_light_fusion.py`, `selfdrive/carrot/log_monitor.py` |
| **P3** | Lint 合规（`TID251` / `F821` / 缩进）与测试质量升级 | ⚠️ 部分完成 | 消除 `unittest` 与非 `openpilot.*` 导入导致的 CI/Ruff 阻塞；补齐行为级单测；清理注释与小重复 | `selfdrive/carrot/tests/*`, `selfdrive/car/cruise.py`, `selfdrive/controls/lib/desire_helper.py`, `selfdrive/modeld/dmonitoringmodeld.py`, `scripts/build_installer.py` |

---

## 二、分项详细优化方案

### P0-1：`e2eStopped` 前车起步释放增加安全门控与防抖 ✅
- **涉及文件**：`selfdrive/carrot/carrot_functions.py`（`CarrotPlanner.update`，原约 424–428 行；现 gates 在 `:241-276`，调用在 `:460-487`）
- **根因问题**：
  1. 当前 `not self.carrot_stay_stop and radarstate.leadOne.vLead > 1.0 and radarstate.leadOne.dRel > 3.0` 缺少距离上限与红灯约束。红灯停稳期间若原前车变道或闯红灯离开、雷达重新捕获远处运动车辆（如 `dRel = 35m`），或处于仅红灯停车模式（`trafficLightDetectMode == 1`）时，会单帧退出 `XState.e2eStopped` 进入 `XState.lead`，有跟车误闯红灯及急蹿急刹风险。
  2. 缺少防抖计数或 `stopping_count` 保护，单帧雷达速度毛刺即可误触发起步。
- **优化方案**：
  1. **增加距离区间上限与停止线相对约束**：起步释放仅针对“本车停止线附近刚起步的前车”，限制 `dRel` 在合理近距窗口内（例如 `3.0 < dRel <= 15.0` 或 `(dRel - stop_model_x) < 6.0`），避免捕获路口对向或前方远车。
  2. **补齐红灯状态与模式门控**：当 `trafficState == TrafficState.red` 或 `trafficLightDetectMode == 1` 时禁止仅凭 `vLead > 1.0` 无条件退出红灯停止；仅在非红灯强制停车状态，或已确认绿灯/无红灯压线前车贴近起步（且 `dRel` 处于跟车起步安全距离内）才释放，并在 `trafficLightDetectMode == 1` 下保持红灯硬约束。
  3. **引入连续帧防抖与 `stopping_count` 校验**：要求 `vLead > 1.0` 连续满足 N 帧（如 `>= 3` 帧，即 0.15s @ 20Hz）且 `stopping_count == 0`，过滤单帧雷达速度毛刺；将判断逻辑抽取为 `CarrotPlanner` 内的可测纯方法（如 `_should_release_e2e_stopped_for_lead(...)`）。
- **TDD 验收标准**：
  - 修改 `selfdrive/carrot/tests/test_s1_red_light_lock_zero.py`，直接调用生产方法（不再复制条件表达式），覆盖：红灯远车 `dRel=35m, vLead=5.0` 不释放、单帧 `vLead` 毛刺不释放、`trafficLightDetectMode == 1` 红灯不误放、绿灯/无红灯下近距前车连续起步正常释放。
- **实现状态**：✅ 纯方法 `_should_release_e2e_stopped_for_lead`（`carrot_functions.py:241-276`）含距离窗口、红灯/mode 拦截、`lead_release_count >= 3` 防抖、`stopping_count == 0` 守卫；测试 `test_s1_red_light_lock_zero.py` 已扩充 +59 行。

---

### P0-2：修复 NanoDet-Plus 320 解码网格中心偏移与缺失 NMS ✅
- **涉及文件**：`selfdrive/carrot/obstacle_postprocess.py`（`decode_nanodet_output`、`_build_nanodet_grid`、`evaluate_right_near_obstacles`）
- **根因问题**：
  1. 第 111–112 行网格中心使用 `(gx + 0.5) * s`，而官方 `NanoDetPlusHead.get_single_level_center_priors` 使用 `gx * s`（无 `+0.5`）。在 `stride=64`（或 `32`）下导致检测框向右下系统性偏移，污染 `y2` 接地点测距和 `x_center` 横向偏移。
  2. `decode_nanodet_output` 未执行 NMS，同一障碍物在相邻网格及多 stride 上命中的候选框全部透传，导致 `ObstacleSummary.count` 重复累加。
  3. 每次有检出帧重复执行 `np.meshgrid` 构造恒定网格与 `bins`，且未校验 `preds.ndim` 与 `preds.shape[-1]`。
- **优化方案**：
  1. **修正网格中心公式**：移除 `+ 0.5`，改为 `(gx * s) / input_size` 与 `(gy * s) / input_size`（后续若实车模型导出头确有偏移差异，可通过参数开关标定，默认对齐官方无偏中心）。
  2. **静态缓存网格与 DFL bins**：提取 `@functools.lru_cache(maxsize=4)` 辅助函数 `_get_nanodet_priors(input_size, strides)` 缓存 `cx, cy, stride_norm` 与 `bins`，消除每帧重复 `meshgrid` 分配。
  3. **补齐输入形状校验与轻量级 NMS**：
     - 校验 `preds.ndim in (2, 3)` 及 `preds.shape[-1] == 80 + 4 * (reg_max + 1)`（否则安全返回 `[]` 并记一次限频告警，不抛未捕获异常）。
     - 复用或抽取轻量级同类 NMS（IoU 阈值如 `0.45`，按 `score` 降序抑制重叠框），确保 `ObstacleSummary.count` 反映真实目标数而非锚点命中数。
- **TDD 验收标准**：
  - 在 `selfdrive/carrot/tests/test_obstacle_postprocess.py` 增加：① 精确网格中心坐标还原断言（验证无 `+0.5` 偏移）；② 相邻多 anchor / 多 stride 重叠框 NMS 去重后 `count == 1` 断言；③ 非法 `preds.shape` 防御返回空列表断言。
- **实现状态**：✅ 无偏中心见 `obstacle_postprocess.py:131-132`，`lru_cache` 先验见 `:123-138`，NMS 见 `:201-218`，shape 防御见 `:151-152`。

---

### P1-1：`amap_navi` 与 `vision_shadow` 线程锁、原子更新、`monotonic` 时钟与 `null` 容错 ⚠️
- **涉及文件**：`selfdrive/carrot/amap_navi.py`（1049、1068 行附近）、`selfdrive/carrot/vision_shadow.py`（全文件）
- **根因问题**：
  1. `_lane_recv_thread` 未持有 `self._lock` 即调用 `apply_lane_shadow_payload` 与 `reset_lane_shadow`，与 `_data_deal_thread` 并发读写 `shared_data`。
  2. `apply_lane_shadow_payload` 先写 `left_lane/right_lane` 再解析 `obs_right/obs_dist`，若遇到 JSON `null`（如 `"obs_right": null`）或非法值会抛 `TypeError`/`ValueError`，留下半更新状态且导致整条 4213 车道线报文被丢弃。
  3. `reset_lane_shadow` 漏重置 `obs_shadow_ts`。
  4. `vision_shadow.py` 使用 `time.time()` 做 2 秒日志节流，GPS/NTP 校时向后回调会导致长期静默；且 `vision_shadow.py` 直接操纵 `SharedData` 7 个内部字段（*Feature Envy*）。
- **优化方案**：
  1. **收拢状态更新到 `SharedData` 或无副作用解析 + 持锁原子提交**：
     - 先在无锁阶段完成所有字段的容错解析（处理 `None` / 非数字字符串的默认值回退），确保 `obs_right: null` 不会破坏同帧 `left_lane/right_lane` 更新。
     - 在 `amap_navi._lane_recv_thread` 中通过 `with self._lock:` 原子更新 `shared_data`（日志记录放在锁外执行，避免 I/O 持锁）。
  2. **完善重置与单调时钟**：
     - `reset_lane_shadow` 同步清零 `obs_shadow_ts = 0.0`（以及 `obs_shadow_log_ts` 若需重置，或保留独立日志节流时间戳）。
     - 节流默认时钟由 `time.time()` 改为 `time.monotonic()`，并保持可选 `now_fn` 注入以便单测。
- **TDD 验收标准**：
  - 在 `selfdrive/carrot/tests/test_vision_shadow_ingest.py` 新增：① `"obs_right": null, "obs_dist": null, "left_lane": 1` 混合报文不丢包且正常更新 `left_lane`；② `reset_lane_shadow` 完整清零包含 `obs_shadow_ts` 在内的全部影子字段；③ 模拟 `time.monotonic()` 回调/边界场景仍按 2 秒节流输出。
- **实现状态**：⚠️ 主体已完成——持锁更新见 `amap_navi.py:1049,1069`，容错解析见 `vision_shadow.py:9-24`，单调时钟见 `:33`，重置清零见 `:74`。**残留**：`log_fn=cloudlog.info` 仍在锁内调用（`amap_navi.py:1050`），与「日志放在锁外」的要求有偏差，见残留待办 R2。

---

### P1-2：`lane_runner` 异常隔离、空帧休眠、缺依赖优雅处理与协议空值防御 ⚠️
- **涉及文件**：`selfdrive/carrot/lane_runner.py`、`selfdrive/carrot/lane_protocol.py`
- **根因问题**：
  1. `lane_runner.py:76-78` 加载 `obs_session` 与 `106-109` 推理未做独立异常捕获，可选障碍物模型故障会拖垮主 `lane.onnx` 进程。
  2. `lane_runner.py:129` `nv12_to_rgb(...)` 在 `try` 块外，VisionIPC 异常帧会杀掉整个守护进程。
  3. `lane_runner.py:126-128` `buf is None` 时 `continue` 跳过 `rk.keep_time()`，造成 CPU 100% 空转。
  4. `lane_runner.py:82,135` `self.last_frame_ms` 只写不读（死属性）；`self.sock` 未在退出时关闭；使用 `print` 而非 `cloudlog`；硬编码 `320` 未引用共享常量 `OBS_INPUT_SIZE`。
  5. `lane_protocol.py:27` 当 `obs_right=False, obs_dist=None` 时 `obs_dist > 0` 会抛出 `TypeError`。
- **优化方案**：
  1. **单模型失败静默降级**：将 `obs_session` 初始化与每帧 `obs_session.run` 独立包裹在 `try/except Exception` 中；初始化失败设 `self.obs_session = None` 并 `cloudlog.warning`；单帧异常时仅降级为空 `ObstacleSummary()`，保证 `lane.onnx` 与 UDP 4213 持续输出。
  2. **保护主循环与修复空帧忙等**：将 `nv12_to_rgb` 移入 `try` 块；在 `buf is None` 时调用 `rk.keep_time()`（或轻量 `time.sleep(0.05)`）防止空转；`try/finally` 确保 `self.sock.close()`；用 `cloudlog` 替换调试 `print`（启动横幅除外或统一 `cloudlog.info`）；删除无用 `last_frame_ms`。
  3. **缺依赖退出优化**：评估是否通过 `Ratekeeper`/阻塞休眠或 `process_config.py` 条件开关避免缺 `/data/python_pkgs` 时不断触发 `process_not_running` error 刷屏。
  4. **协议空值防御**：`lane_protocol.py:27` 改为 `obs_dist is not None and obs_dist > 0`（并补充参数与返回值类型注解，共享 `OBS_INPUT_SIZE = 320`）。
- **TDD 验收标准**：
  - 在 `test_lane_runtime.py` 增加行为级 Mock 单测：① `obs_session` 初始化抛异常时 `LaneRunner` 仍能正常初始化并产出车道线帧；② `obs_session.run` 单帧抛异常时主 `lane.onnx` 推理与 `sendto` 不中断；③ `nv12_to_rgb` 抛异常时不崩溃退出。
  - 在 `test_lane_protocol.py` 增加 `build_lane_payload(1, 1, obs_right=False, obs_dist=None)` 用例验证不再抛 `TypeError`。
- **实现状态**：⚠️ 主体已完成——obs 初始化/推理 try 见 `lane_runner.py:76-85,112-119`，`nv12_to_rgb` 在 try 内见 `:141-146`，空帧 `keep_time` 见 `:138-140`，`sock.close` 见 `:148-152`，协议空值守卫见 `lane_protocol.py:29`。**残留**：`lane_runner.py:114` 仍用字面量 `320`，未引用 `OBS_INPUT_SIZE = 320`，见残留待办 R3。

---

### P2-1：视觉障碍物几何标定、等比 Letterbox 与类别映射对齐 ✅
- **涉及文件**：`selfdrive/carrot/obstacle_postprocess.py`、`docs/C3_VISION_AI_PLAN.md`
- **根因问题**：
  1. `COCO_TARGET_IDS = {0: "person", 1: "bicycle", 3: "motorcycle"}` 遗漏 `car`（COCO id=2），且声明的 `traffic_cone` 在标准 COCO 80 类中不存在。
  2. `to_nanodet_input` 使用直接非等比拉伸（1928×1208 → 320×320），导致纵横比畸变；`HALF_TAN_FOV = 0.45` 高估 C3 前视摄像头实际半视场正切（约 `0.364`）约 24%。
- **优化方案**：
  1. 明确 `COCO_TARGET_IDS` 补齐 `2: "car"`，并在文档与常量注释中明确区分：**COCO 通用模型输出类别**（`person/bicycle/motorcycle/car`）与 **Stage 3.5/4 微调模型扩展类别**（`traffic_cone`），避免死代码或误导性期望。
  2. `to_nanodet_input` 改用 **等比 Letterbox 缩放 + 灰边填充**（并记录 `scale, pad_x, pad_y`），在 `decode_nanodet_output` 中将坐标还原回原始图像归一化坐标系，消除拉伸变形导致的测距与横向位置误差。
  3. 将 `HALF_TAN_FOV` 校准为与 `common/transformations/camera.py` 一致的基准常量（并具名所有标定参数如像素估算系数）。
- **TDD 验收标准**：
  - 在 `test_obstacle_postprocess.py` 增加 1928×1208 经 letterbox 到 320×320 后的反算归一化坐标测试与 `car` 类别解码测试。
- **实现状态**：✅ `COCO_TARGET_IDS` 已含 `2: "car"` 且注释区分 COCO/微调类别（`obstacle_postprocess.py:8-10`），`HALF_TAN_FOV = 0.364`（`:20`），letterbox 实现见 `:86-108`。

---

### P2-2：单进程分频调度、`traffic_light_fusion` 完备性及 `8089` 日志可观测性 ⚠️
- **涉及文件**：`selfdrive/carrot/lane_runner.py`、`selfdrive/carrot/traffic_light_fusion.py`、`selfdrive/carrot/amap_navi.py`
- **根因问题**：
  1. `lane_runner.py` 同步串行跑 `lane.onnx`（~552ms）和 NanoDet，未实现 `docs/C3_VISION_AI_PLAN.md` 规划的分频调度，目标检测帧率被 `lane.onnx` 拖死在 `< 1.8 Hz`。
  2. `traffic_light_fusion.py` 缺黄灯态、高德左转绿灯冲突处理、时间戳过期衰减，且重复定义了与 `traffic_light.py` 冲突的状态常量，目前无生产调用方。
  3. `amap_navi.py` 用 `cloudlog.info`（level 20）记录 `[vision-shadow]`，无法在仅过滤 `levelnum >= 40` 的 `8089` 网页看板显示。
- **优化方案**：
  1. **单进程分频调度**：在 `LaneRunner.process_frame` 中引入独立步频计数器/时间门控（例如主循环 5–10 Hz，仅运行轻量障碍物/红绿灯推理；`lane.onnx` 按 `1.5–2.0 Hz` 节流触发并复用最近一次车道线结果广播），确保障碍物检测不被重模型阻塞。
  2. **完善 `traffic_light_fusion.py`**：直接复用 `openpilot.selfdrive.carrot.traffic_light` 常量，补齐 **黄灯态**、高德左转专用绿灯（`traffic_state == 3`）不误覆盖规则、以及基于时间戳的视觉过期回退机制（接入主链路时机遵循 Stage 4 实车选型完成之后）。
  3. **日志观测对齐**：在 `docs/C3_VISION_AI_PLAN.md` 中明确 `[vision-shadow]` 通过 SSH 查 `swaglog.*` 或 `/data/log/`，或按需提供独立 HTTP 调试状态接口，不滥用 `cloudlog.error` 污染 `8089` 告警页。
- **TDD 验收标准**：
  - 分频调度后障碍物检测帧率不再被 `lane.onnx` 阻塞（目标 ≥ 5 Hz）；黄灯被保守当作红灯处理；高德左转绿灯不被视觉覆盖；视觉时间戳过期回退高德；`docs/C3_VISION_AI_PLAN.md` 明确 `[vision-shadow]` 观测方式。
- **实现状态**：⚠️ 子项 2 已完成——复用 `traffic_light` 常量（`traffic_light_fusion.py:11-20`）、黄灯态（`:51-52`）、左转冲突（`:63-64`）、时间戳新鲜度（`:42-44`）；仍无生产调用方（仅测试引用），按方案属 Stage 4 之后再接入，符合预期。**残留**：子项 1 分频调度（R1）、子项 3 日志可观测（R4）。

---

### P3：Lint 合规（`TID251` / `F821` / 缩进）、代码卫生与单测重构 ⚠️
- **涉及文件**：`selfdrive/carrot/tests/*.py`、`selfdrive/car/cruise.py`、`selfdrive/controls/lib/desire_helper.py`、`selfdrive/modeld/dmonitoringmodeld.py`、`scripts/build_installer.py`
- **优化方案**：
  1. **全面迁移至纯 `pytest` 与 `openpilot.*` 导入**：
     - 移除所有 `import unittest`、`from unittest import mock` 及未导入即调用的 `unittest.main()`（`F821`）。
     - 使用 `pytest` 原生 `assert`、`monkeypatch`、`pytest.mark.skipif` 替代 `unittest.TestCase` / `skipUnless`（`test_build_installer.py` 移除硬编码本机路径 `E:\汽车\...` 或改由环境变量/临时 fixture 构造测试 ELF）。
     - 统一 `from openpilot.selfdrive...` 导入前缀（修复 `TID251`）。
  2. **修复 4 空格缩进**：将 `test_lane_protocol.py`、`test_lane_runtime.py`、`test_mpv_smooth_lane_change.py` 中新增代码块统一改为 **2 空格** 缩进。
  3. **生产代码微整洁**：
     - `selfdrive/car/cruise.py`：提取 `_prepare_buttons` 中重复的 `base_kph` 舍入逻辑，并在 `test_cruise_button_stability.py` 补充 `is_metric=False` 用例。
     - `selfdrive/controls/lib/desire_helper.py:1266`：修正过时注释 `# fade out over 5.0s` 为 `0.5s`。
     - `selfdrive/modeld/dmonitoringmodeld.py:94-99,118`：为 `readyProb`/`notReadyProb` 默认长度补全原因注释，清理已废弃的 `#sentry.set_tag` 死注释。
     - `scripts/build_installer.py`：增加 `branch`/`repo_url` 非法字符（`\x00`/空白）校验，替换所有匹配槽位或校验唯一性，在 POSIX 下为输出 ELF 设置 `0o755` 可执行权限。
- **实现状态**：⚠️ 生产代码部分已完成——`_round_base_kph` 提取（`cruise.py:373`）、注释修正（`desire_helper.py:1266`）、概率占位符注释与 sentry 死注释清理（`dmonitoringmodeld.py:97,100,118`）、入参校验与 `chmod 0o755`（`build_installer.py`）。测试部分仅完成 import 前缀统一（每文件 2 行），**残留 R5**（unittest→pytest、2 空格缩进、硬编码路径、`is_metric=False` 用例）。

---

## 三、执行与验证节奏（已同步）

原计划的 4 步中，**Step 1–3 的主体改动已在当前工作树落地（未提交）**，Step 4 的生产代码部分已完成。调整后的节奏：

1. **Step 0（当前）**：同步本文档状态（已完成）。
2. **Step 1（待确认）**：校验 `ruff check` + 相关 pytest 后，提交当前工作树的 Step 1–3 主体改动（排除 `scan_report.json` 与 symlink 噪音文件）。
3. **Step 2（待办）**：按下方残留待办 R1→R5 分批修复，每批先 Red → Green 本地 `pytest`，停下等指令再继续。
4. **Step 3（收尾）**：全量 `/usr/local/venv/bin/python -m pytest` + `ruff check`，同步 C3 设备实地验证。

---

## 四、状态总览与残留待办

### 4.1 状态总览

| 项 | 状态 | 当前工作树证据 |
| :--- | :--- | :--- |
| P0-1 `e2eStopped` 安全门控 | ✅ | `carrot_functions.py:241-276`（纯方法）、`:460-487`（调用）、`test_s1_red_light_lock_zero.py` |
| P0-2 NanoDet 解码修正 | ✅ | `obstacle_postprocess.py:131-132,123-138,201-218,151-152` |
| P1-1 锁 / 容错 / 单调时钟 | ⚠️ | `amap_navi.py:1049,1069`；`vision_shadow.py:9-24,33,74`。残留 R2 |
| P1-2 异常隔离 / 空帧休眠 | ⚠️ | `lane_runner.py:76-85,112-119,138-152`；`lane_protocol.py:29`。残留 R3 |
| P2-1 视觉精度 / 类别映射 | ✅ | `obstacle_postprocess.py:8-10,20,86-108` |
| P2-2 分频 / 融合 / 日志 | ⚠️ | 融合完成：`traffic_light_fusion.py:11-20,42-64`。残留 R1、R4 |
| P3 Lint / 测试卫生 | ⚠️ | 生产代码完成；测试仅统一 import。残留 R5 |

### 4.2 残留待办（按风险排序）

**R1 — P2-2 单进程分频调度（真实功能缺口，最高优先）**
- 现状：`lane_runner.py:104-125` 每帧串行跑 `lane.onnx` + NanoDet，固定 `LANE_RUNNER_HZ = 2.0`（`:47`），目标检测帧率被重模型拖死在 < 1.8 Hz。
- 处置：在 `process_frame` 引入独立步频计数器/时间门控——轻量障碍物推理按 5–10 Hz，车道线 `lane.onnx` 按 1.5–2.0 Hz 节流并复用最近一次结果广播。
- 验收：障碍物检测帧率 ≥ 5 Hz，且车道线 UDP 4213 持续输出不中断（行为级 Mock 单测）。

**R2 — P1-1 日志移出锁**
- 现状：`amap_navi.py:1050` 在 `with self._lock:` 内调用 `apply_lane_shadow_payload(..., log_fn=cloudlog.info)`，I/O 持锁。
- 处置：让 `apply_lane_shadow_payload` 仅返回待记录信息，由 `_lane_recv_thread` 在锁外执行 `log_fn`；或传入线程安全队列。
- 验收：`test_vision_shadow_ingest.py` 验证影子状态原子更新且 `log_fn` 在锁外被调。

**R3 — P1-2 共享常量**
- 现状：`lane_runner.py:114` 使用字面量 `320`。
- 处置：改为 `from openpilot.selfdrive.carrot.lane_protocol import OBS_INPUT_SIZE` 并传 `OBS_INPUT_SIZE`。
- 验收：单测断言不存在硬编码 `320`。

**R4 — P2-2 `[vision-shadow]` 日志可观测**
- 现状：`amap_navi.py:1050` 用 `cloudlog.info`（level 20），8089 看板按 `levelnum >= 40` 过滤看不到；`docs/C3_VISION_AI_PLAN.md` 未说明观测方式。
- 处置：在 `docs/C3_VISION_AI_PLAN.md` 明确 `[vision-shadow]` 通过 SSH 查 `swaglog.*` 或 `/data/log/`，不滥用 `cloudlog.error` 污染 8089 告警页。
- 验收：文档包含明确观测路径。

**R5 — P3 测试迁移（工作量最大）**
- 现状：仅完成 `from openpilot.selfdrive...` 导入前缀统一。仍存在：
  - `unittest.main()` 未导入即调用（F821）：`test_lane_protocol.py:45`、`test_lane_runtime.py:75` 等约 20 处
  - `import unittest` / `from unittest import mock`：`test_build_installer.py:5`、`test_lane_runtime.py:6` 等
  - 硬编码路径 `E:\汽车\...`：`test_build_installer.py:10`
  - 4 空格缩进：`test_lane_protocol.py:6-8`、`test_lane_runtime.py:14+`、`test_mpv_smooth_lane_change.py:14+`
  - `is_metric=False` 用例缺失：`test_cruise_button_stability.py:109` 仅有 `True`
- 处置：全量迁移为纯 `pytest`（`assert` / `monkeypatch` / `pytest.mark.skipif`），缩进统一 2 空格，硬编码路径改环境变量/临时 fixture，补 `is_metric=False` 用例。
- 验收：`ruff check .` 通过（`TID251` / `F821` 无告警），相关 pytest 全绿。

### 4.3 环境噪音（非本方案范围，不可提交）

- `D openpilot/selfdrive`、`?? openpilot/cereal`、`?? openpilot/msgq`：Windows NTFS 符号链接退化产物（见 AGENTS.md）。
- `?? scan_report.json`：临时扫描产物。
