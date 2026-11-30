# C3（cp-custo-amap）与客户端（AmapNavi-Reborn）跨端核对及严格测试报告

- **核对时间**：2026-11-30
- **C3 / 本地 / mac-lan 一致版本**：`cp-custo-amap` @ `4bf7152`
- **客户端版本**：`E:\code\AmapNavi-Reborn`（AGP 7.4.2 / Kotlin 1.6.21 / JDK 17）

---

## 一、三端代码同步与设备端严格测试结果

| 环境 | 目标版本 | 执行命令与范围 | 实测结果 |
| :--- | :--- | :--- | :--- |
| **家里 C3 设备 (`192.168.3.243`)** | `4bf7152` | `/usr/local/venv/bin/python -m py_compile`（20 个核心控制与 carrot 文件） | **通过 (`C3_PY_COMPILE_OK`)** |
| **家里 C3 设备 (`192.168.3.243`)** | `4bf7152` | `/usr/local/venv/bin/python -m pytest --noconftest`（22 个核心/新增测试套件） | **124 passed, 2 skipped, 0 failed**（6.60s） |
| **家里 C3 设备 (`192.168.3.243`)** | `4bf7152` | 逐文件全量 `selfdrive/carrot/tests/test_*.py`（共 63 个测试文件） | **62 个文件通过，仅 1 个历史文件失败**（`test_amap_blinker_contract.py`: 1 error） |
| **家里 C3 设备 (`192.168.3.243`)** | `4bf7152` | `SoftRestartTriggered` 软重启 + 端口/进程检查 + 实机 UDP `4210` 握手 + `SubMaster` | `carrot_man`（PID 37093）单实例健康；UDP `4210/4213/4215/7705/7706/12345` 监听正常；`c3_ping` 返回 `c3_pong (auth: true)`；`carrotMan=True`, `amapNavi=True` |
| **客户端 (`E:\code\AmapNavi-Reborn`)** | 当前工作区 | `$env:JAVA_HOME="D:\jdk-17"; .\gradlew.bat testDebugUnitTest --rerun-tasks --offline` | **BUILD SUCCESSFUL（26 个测试文件，223 tests, 0 failures, 0 errors, 0 skipped）** |
| **mac-lan (`/Users/yiyao/Documents/code/openpilot-ck89757`)** | `4bf7152` | `git pull --ff-only origin cp-custo-amap` | 已与本地、C3 完全同步 |

> 注：在 C3 首轮测试中成功捕获 `lane_runner.py` 缺少 `self.last_frame_ms` 心跳更新导致的 2 项失败（`test_lane_runner_frame_guard.py`），已于 `4bf7152` 修复并在 C3 重跑全部转绿。

---

## 二、客户端 `AmapNavi-Reborn` 与 C3 跨端协议核对结果

### 1. 端口与安全加固兼容性
- **客户端实际使用的端口**：仅 UDP `4210/5510`（设备发现）、UDP `7705`（车机 → C3 控制）、UDP `7706`（C3 → 车机 10Hz 遥测）。**不使用** `4212/4213`、`4215`、`12345`、`7709`、`7710`、`8088`、`8089`。
- **近期安全加固未误伤客户端主链路**：
  - `is_control_trusted` 限制 `epochTime/timezone` 远程授时仅允许白名单/回环；客户端不向 `7706` 发包授时，不受影响。
  - `log_monitor.py` 的 `escape_html` 与 `web_interface.py` 的 `EXPORT_KEY_BLACKLIST` 不被客户端调用，零影响。
  - C3 `lane_runner` 与 `amap_navi` 的 `4213` `resp="lane"` 通道与客户端完全隔离，无端口或数据覆盖冲突。

### 2. 跨端发现的 4 项结构性不匹配 / 隐患（需后续规划处理）
1. **发现超时窗口过紧 & 手动 IP 未触发 C3 登记**：
   - C3 `amap_navi.py:1689` 客户端超时驱逐阈值为 `1.0s`，客户端 `UdpDeviceDiscovery.kt:38` 探针周期为 `800ms`，仅 200ms 抖动余量易触发断连重连。
   - 客户端 `UdpDeviceActivity.kt:59` 手动设置 `targetAddress` 时不会主动向该 IP 发送 `c3_ping:4210`，在广播受限热点下 C3 不会自动向 `7706` 推流遥测。
2. **`SPEED_LIMIT` 控制断链**：
   - 客户端在「定速微调 ±5」和「高速匝道平滑减速」时向 C3 `7705` 发送 `cmd="SPEED_LIMIT"`；C3 `carrot_serv` 仅写入 `nRoadLimitSpeed`，但因客户端不唤醒 `active_carrot >= 2` 且 `cruise.py` 只认 `"CRUISE"` / `"SPEED"`，**该指令当前不会改变实际巡航车速**。
3. **红绿灯无上行 & 状态码 `3` 语义冲突**：
   - 客户端未向 C3 发送 `4215` 红绿灯状态；且客户端/高德中 `trafficLightStatus=3` 表示**黄灯**，而 C3 `carrot_serv` / `carrot_functions` 中 `trafficState=3` 表示**左转专用绿灯放行**。若后续打通上行必须做状态码映射（不能直接透传 `3`）。
4. **`CarrotUdpAllowedIps` 白名单参数键未注册**：
   - `CarrotUdpAllowedIps` 未加入 `common/params_keys.h`，导致 `UnifiedParams.get()` 必抛 `UnknownKeyName`，仅能通过环境变量 `CARROT_UDP_ALLOWED_IPS` 生效，Web 8088 保存接口无法持久化生效。
5. **额外注记**：
   - `AmapNavi-Reborn` 下发 `"LANECHANGE"` 在 `desire_helper.py` 中维持 `0.2s`（4 帧），而客户端 `OvertakeStateMachine.kt` 等待 `4500ms` 超时。
   - 客户端端 `UdpDeviceDiscovery.kt` 与 `CarrotUdpClient.kt` 目前无直接 JVM 单元测试覆盖（223 个单测覆盖了 `CarrotTelemetryParser`、解码器、状态机、安全评估与仪表投影等模块）。
