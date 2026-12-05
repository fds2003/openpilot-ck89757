# C3（库斯途）实车调优、运维与上路验证记录

> 基线分支：`cp-custo-amap`（`https://github.com/fds2003/openpilot-ck89757.git`）  
> 最后更新：2026-12-05

---

## 1. 设备连接与重装入口

- **SSH 目标**：
  - 回到家里：`comma@192.168.3.243`
  - 在车上：`comma@192.168.43.182`
- **C3 局域网端口**：
  - UDP：`4210`（设备发现）、`7705`（车机控制指令）、`7706`（遥测）、`4211` / `4213` / `4215`、`12345`
  - TCP：`8088`（Web 界面）、`8089`（只读日志监控看板：`http://<C3_IP>:8089/`）
- **阿里云自定义安装地址**（部署于 `aliyun-edge:/var/www/op/`）：
  - `op.ouyh.top/cp-custo-amap`（当前主用分支，指向 GitHub `cp-custo-amap`）
  - `op.ouyh.top/custo-new`（备用分支，指向 GitHub `custo-new`）
  - 生成工具：[scripts/build_installer.py](../scripts/build_installer.py)

---

## 2. 本次问题排查与代码修复（均已 TDD 验证）

| 问题现象 | 根因定位 | 修复文件与提交 | TDD 测试文件 |
| :--- | :--- | :--- | :--- |
| 驾驶监控崩溃 / `Distraction Level Too High` | `DriverData` 无 `phoneProb` 且 `sentry` 未定义；旧模型不输出 `readyProb`/`notReadyProb` 导致 `faceDetected=False` | [dmonitoringmodeld.py](../selfdrive/modeld/dmonitoringmodeld.py) (`707758b`, `56ad9f7`) | [test_p1_carrot_fixes.py](../selfdrive/carrot/tests/test_p1_carrot_fixes.py) |
| 打转向灯变道偏慢 | `LANE_CHANGE_STEP_CUSTO = 1.2 * DT_MDL`（~0.83s），慢于 `custo-new` 的 `2 * DT_MDL`（0.5s） | [desire_helper.py](../selfdrive/controls/lib/desire_helper.py#L22) (`91059d2`) | [test_mpv_smooth_lane_change.py](../selfdrive/carrot/tests/test_mpv_smooth_lane_change.py) |
| 提示音一直循环播放 | Carrot 单次提示音在 `sound_list` 中循环次数被设为 `None`（无限循环） | [soundd.py](../selfdrive/ui/soundd.py#L43-L78) (`91059d2`) | [test_soundd_alerts.py](../selfdrive/carrot/tests/test_soundd_alerts.py) |
| 调节巡航限定车速跳动 | `button_long_time = 40`（0.4s）过短易误触 `+10`，且取整前未 `round(..., 1)` | [cruise.py](../selfdrive/car/cruise.py#L402-L441) (`b629bb7`) | [test_cruise_button_stability.py](../selfdrive/carrot/tests/test_cruise_button_stability.py) |
| 前车起步后卡死不动（需踩油门才走） | `XState.e2eStopped` 仅允许 `(dRel - stop_model_x) < 2.0` 退出，前车开远后反而不满足条件导致死锁 | [carrot_functions.py](../selfdrive/carrot/carrot_functions.py#L421-L428) (`4e49eb9`, `718d64b`) | [test_s1_red_light_lock_zero.py](../selfdrive/carrot/tests/test_s1_red_light_lock_zero.py) |
| 车上 C3 锁死 Dashcam Mode（开 Openpilot 无效） | `car_helpers.py` 设 `skip_fw_query=True`，`HYUNDAI_CUSTIN_1ST_GEN` 缺纯 CAN `FINGERPRINTS` 且未设 `CarSelected3`，回退 `MOCK` 并缓存 | [fingerprints.py](../opendbc_repo/opendbc/car/hyundai/fingerprints.py#L1324-L1337) (`d9bf12c`) | [test_custin_specs_and_interface.py](../selfdrive/carrot/tests/test_custin_specs_and_interface.py) |
| 上路风扇噪声大 / CPU 满载发热 | `process_config.py` 同时开启冗余 `lane` 与 `lane_runner`；`lane_runner` 2Hz 跑 `~552ms` `lane.onnx` 加上可选 `nanodet` 满载大核 | [process_config.py](../system/manager/process_config.py#L146), [lane_runner.py](../selfdrive/carrot/lane_runner.py#L47-L49) (`2aded37`) | [test_lane_runtime.py](../selfdrive/carrot/tests/test_lane_runtime.py) |

---

## 3. 车机当前生效参数（`192.168.3.243`）

- `CruiseSpeedUnitBasic = 1`（短按精确 `±1 km/h`，长按 0.5s `±10 km/h`）
- `AutoGasSyncSpeed = 0`（关闭踩油门自动改写巡航限定车速）
- `StopDistanceCarrot = 420`（跟停距离 `4.2 m`，原 `550`）
- `SpeedFromPCM = 2`（保持现状，先上路实测）
- `BsdDelayTime = 10`（1.0s 盲区延迟）

---

## 4. 实车上路验证清单与后续微调预案

1. **巡航调速跳动**：
   - 先保持 `SpeedFromPCM = 2` 上路验证（保留高德限速与弯道联动）。
   - 若确认使用原车 SCC 纵控且仪表仍与 C3 抢按键跳动，再将 `SpeedFromPCM` 改为 `1`（纯跟随原车仪表，禁止 CAN 模拟按键）。
2. **前车起步响应**：
   - 观察红灯停稳后前车开走是否能自动切入跟车起步、不再需要踩油门解锁。
   - 若起步初段仍偏柔，可将 [longitudinal_planner.py](../selfdrive/controls/lib/longitudinal_planner.py#L295) 的 `_jerk_factor` 从 `1.5` 调回接近 `custo-new` 的 `1.0`（或配置 `StartAccel`）。
3. **打灯变道响应**：
   - 观察 `0.5s` 淡出步进的变道跟手度。
   - 若打灯刚过旁车后等待偏久，可将 `BsdDelayTime` 从 `10`（1.0s）调小至 `5`（0.5s）。

---

## 5. 系统防重置与运维注意事项（源自 `/usr/comma/comma.sh`）

- 开机黑屏 / Logo 阶段**不要触碰屏幕**：`touch_count > 4` 会直接触发 `/usr/comma/reset`。
- 避免写入 `/data` 期间直接拔电（确保 `/data` ext4 `data=ordered` 与 `has_journal` 正常落盘，防止 `! mountpoint -q /data` 触发重置）。
- 切换分支后若存在旧 `/data/safe_staging/finalized`，重启会被回滚覆盖，须先清理再 `reboot`。

---

## 6. 2026-12-05 实车排障与温控优化记录

1. **车上 C3（`192.168.43.182`）解除 Dashcam Mode 锁死（`d9bf12c`）**
   - **现象**：设置中 `OpenpilotEnabledToggle = 1`，但界面始终显示 Dashcam Mode；`CarParams` 与 `CarParamsCache` 均锁定为 `mock MOCK (dashcamOnly=True, passive=True)`。
   - **实机根因**：`car_helpers.py:90` 固定 `skip_fw_query=True` 跳过 UDS 固件查询，而 `hyundai/fingerprints.py` 仅录入了库斯途 `FW_VERSIONS`、缺失纯 CAN `FINGERPRINTS`；在未配置 `CarSelected3` 时，每次启动必定报 `"car doesn't match any fingerprints"` 并缓存为 `MOCK`。
   - **处置与实机验证**：
     - 车上 C3 写入 `CarSelected3 = "Hyundai Custin 2023"`、移除 `CarParamsCache`/`Offroad_CarUnrecognized` 并重启后，实测 `CarParams` 立即恢复 `brand=hyundai, fp=HYUNDAI_CUSTIN_1ST_GEN, dashcamOnly=False, passive=False, safety=[<hyundai enum>]`。
     - 将实车 `/data/params/d/FingerPrints` bus 0 全部 70 个报文 ID/长度补入 `hyundai/fingerprints.py` `FINGERPRINTS`，并通过 `scp` 在车上 C3 实测 `eliminate_incompatible_cars` 唯一命中 `[<CAR.HYUNDAI_CUSTIN_1ST_GEN>]`（`3 passed in 0.39s`）。
2. **热负载与风扇噪声优化（`2aded37`）**
   - **调整内容**：注释 [process_config.py:146](../system/manager/process_config.py#L146) 冗余的旧版 `selfdrive.carrot.lane`（停用 `8888` 视频流调试页）；将 `lane_runner.py` 默认 `LANE_RUNNER_HZ` / `LANE_INFER_INTERVAL_S` 调整为 `1.0`（留出 ~450ms CPU 散热间隔）；新增 `OBS_SHADOW_ENABLED`（默认 `"0"`）默认关闭未接控车的 `nanodet` 模型（路测采影子日志时设 `OBS_SHADOW_ENABLED=1` 启用）。
   - **预期与后续待验**：可显著降低并发 CPU 满载造成的 `>75°C` 高转速啸叫；原版 [fan_controller.py](../system/hardware/fan_controller.py#L25) 在上路 `ignition=True` 时仍保持最低 `30%` 基础转速。待下次连上 C3 时补充实测 `deviceState`（`maxTempC`、`fanSpeedPercentDesired`）与 `ps` 占用排名。
