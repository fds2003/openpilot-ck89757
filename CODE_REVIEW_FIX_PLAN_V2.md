# Code Review 修复清单 V2（全盘审查第二轮）

> 审查范围：`24b7ff2...HEAD`（05f44af6，227 文件，+41k 行自定义代码全量复审）
> 生成时间：2026-11-30
> 前轮清单 `CODE_REVIEW_FIX_PLAN.md` 已全部关闭，本清单为其后续轮次。
> 两轴沿用：Standards（标准/红线）/ Spec（正确性/安全）。P0 = 设备无法运行，P1 = 功能/安全缺陷，P2 = 应修，P3 = 卫生清理。
>
> **执行纪律**（沿用 AGENTS.md）：每修复一项独立走 TDD（先写 RED 测试并确认失败 → 实现转 GREEN → 全量 carrot 回归）→ 立即 commit（中文 conventional 风格，注明 TDD GREEN）→ push `origin/cp-custo-amap`。一次一个独立提交，不攒批。
>
> **新增共性红线**：本轮 P0-1 暴露了"文本契约测试抓不到语法错误"的盲区，修复完成后须在提交前流程加 `py_compile` 冒烟（见 §5）。

---

## P0 — 设备无法运行（阻断级）

- [x] **P0-1 (Standards) desire_helper.py:1155 f-string 复用引号，Python 3.11 SyntaxError**
  - 位置：`selfdrive/controls/lib/desire_helper.py:1155`
  - 问题：`cloudlog.info(f'driver lane change bsd {'left' if blinker_state == BLINKER_LEFT else 'right'} blocked')` —— f-string 内复用单引号是 PEP 701（Python 3.12+）特性；C3 设备运行 Python **3.11.4**，实测 `py_compile` 报 `SyntaxError: f-string: expecting '}'`。
  - 影响：`controlsd` 及一切 import desire_helper 的进程在当前 HEAD 启动即崩，**设备不可部署**。1150 行同款日志用双引号外壳所以正常，属单行笔误。
  - 修复：外壳改双引号（与 1150 行对齐）。
  - TDD 测试（RED→GREEN 已验证）：
    - 新增 `selfdrive/carrot/tests/test_py311_compile_smoke.py`：对全部控制链路生产文件（desire_helper / radard / longcontrol / longitudinal_planner / lane_planner_2 / rear_gate / amap_navi / carrot_man / carrot_serv / lane_runner 等 23 个）用 `compile()` 断言可编译；非 3.11 解释器 skip，由设备 c3_update.sh §4 py_compile 清单兜底。
    - RED 验证：修复前该测试在 3.11 下失败于 `desire_helper.py:1155: f-string: expecting '}'`。
  - 验收：3.11 下冒烟全绿；`test_no_stdout_print.py` 等 desire_helper 契约测试回归通过。
  - 风险：无（单字符级修复）。

## P1 — 功能 / 安全缺陷

- [x] **P1-1 (Spec) radard.py OP-01 位置键控在行驶速度下失效，龙门架过滤可能整体失能**
  - 位置：`selfdrive/controls/radard.py:502-565`
  - 问题：`_lead_position_key` 以 `round(dRel, 1)`（0.1m 分辨率）为键。自车 20m/s 时静止龙门架的 dRel 每帧（50Hz）变化约 0.4m → 每帧新键 → `stable_count` 永远为 0，`confirmed`（≥5）永不成立。同时旧 `_is_overpass` 的快速兜底（stable_count≥3）被删除，Track 路径只走追踪器。docstring 写"1m 分辨率"与代码 0.1m 不符。
  - 影响：高架/龙门架误刹过滤在真正需要的高速工况下可能完全失效（vLead≈0 判据本身没问题，问题在键控）。
  - 修复：键改粗粒度空间分桶（如 `round(drel/2), round(yrel/0.5)`），"距离稳定"判据从逐帧 dRel 差改为桶内 `total_frames` 累计（连续 ≥5 帧落在同一 2m 桶且特征不变即认定静止贴合）。
  - TDD 测试：新增 `test_overpass_position_key.py`（纯逻辑 FakeTrack）：
    1. RED：20m/s 逼近静止目标连续 20 帧 → 现实现 confirmed 恒 False；
    2. GREEN：修复后第 5-6 帧 confirmed 变 True；
    3. 反例：移动目标（vLead>1）与横向偏离（|y|>1.5）确认 False；
    4. 老化：目标消失 20 帧后 tracker 条目被 prune。
  - 验收：单元测试全绿 + 实车/回放验证——高速过龙门架时 `[RADAR-OVERPASS]` 日志出现且主 track 被过滤、正常前车不受影响。**必须实车复验后才算关闭**（登记进《库斯途待实车验证》清单）。

- [x] **P1-2 (Spec) amap_navi.py:691 `v_ego_m` 为 None 时直接比较，炸 `_data_deal_thread`**
  - 位置：`selfdrive/carrot/amap_navi.py:688-694`（standstill 缺失分支在 v_ego 赋值前执行）
  - 修复：显式判空（`v_ego_m is not None and v_ego_m < 0.1`），异常帧保持默认而非 TypeError。
  - TDD：`test_amap_navi_networking.py` 扩用例：`standstill=None, v_ego=None` 调 `update_navi_carstate` 不抛异常。

- [x] **P1-3 (Spec) RadarSpeedEstimator.update(None, None) TypeError**
  - 位置：`selfdrive/carrot/amap_navi.py:41-57` + 调用点 L1355/1361/1394/1399
  - 问题：`blindspot` 帧缺 `dist_time` 时 `update(None, None)` 走 `t_ms - self.last_t_ms` TypeError，被外层捕获后每次 `print(json_obj)` 刷屏，速度估计断流。
  - 修复（两层）：`update()` 入口 `dist_mm is None and t_ms is None` 返回 None；`_update_sensors` 对 `dist_timems is None` 用本地时钟 `int(time.time()*1000)` 兜底。
  - TDD：新增 `test_radar_speed_estimator.py`：`update(None, None)` / `update(dist, None)` 不抛异常；缺 `dist_time` 的 blindspot JSON 走 `_process_single_packet` 不进异常分支。

- [x] **P1-4 (Standards/安全) carrot_serv.py:1524-1533 `_update_system_time` 死代码内藏命令注入**
  - 位置：`selfdrive/carrot/carrot_serv.py:1524-1533`；关联 `set_time` L1535-1570
  - 问题：`os.system(f"sudo timedatectl set-timezone {timezone_remote}")`，timezone 源自车机 JSON，S-4 默认同网段自动学习 → 局域网任意主机可注入 root 命令。当前无调用方（死代码）；`set_time` 的 zoneinfo 路径允许 `../` 穿越。
  - 修复：删除 `_update_system_time`；`set_time` 时区白名单校验（正则 + resolve 后必须位于 `/usr/share/zoneinfo/` 下）；`update()` L1583 调用点仅 `CarrotUdpAllowedIps` 显式白名单源允许 set_time。
  - TDD：`test_s1_s5_security.py` 扩展：合法时区通过 / `../../etc` 拒绝 / `x; reboot` 拒绝 / 学习态源携带恶意 timezone 不写时间；静态契约断言全文无 `os.system(`。

## P2 — 应修

- [x] **P2-1 (Standards) carrot_man.py:325 `debug_print` 未定义** → `cloudlog.error`；契约测试断言全文无 `debug_print`。
- [x] **P2-2 (Standards) carrot_man.py:1137 `import traceback` 位于文件末尾** → 挪到文件头 import 区；契约测试断言 import 位于头部。
- [x] **P2-3 (Standards/安全) log_monitor.py:126-129 存储型 XSS**：innerHTML 直插日志内容 → 抽 `escape_html()` 纯函数转义 + TDD。
- [x] **P2-4 (Spec) lane_runner.py:129 畸形帧杀进程**：`nv12_to_rgb` 移入 try，异常 cloudlog.warning 后 continue；循环体最小重构为可单测。
- [x] **P2-5 (Standards/安全) 参数导出面与空值**：`fetch_params` 导出键黑名单（DongleId/GitBranch 等）；carrot_man.py:827 等三处 `Params().get(...).decode` None 兜底。
- [x] **P2-6 (Spec) 控制类指令源信任门槛**：`udp_trust.py` 新增 `is_control_trusted(ip, allowed)`；`set_time`、`SPEED_LIMIT`、`OVERTAKE`/`LANECHANGE` 仅回环或显式白名单源可执行，学习态源只读遥测；与 P1-4 门槛共用 helper。
- [x] **P2-7 (Standards) desire_helper.py:1264 注释矛盾**："fade out over 5.0s" 实为 `2.0*DT_MDL`（0.5s，测试契约即 0.5s）→ 改注释（docs-only）。
- [x] **P2-8 (Standards) amap_navi / carrot_man 控制线程 print 直写 stdout**：全量改 cloudlog（高频降 debug）；新增 `test_no_stdout_print_carrot.py` 覆盖 amap_navi/carrot_man/carrot_serv。

## P3 — 卫生清理（打包提交 + 单独可回滚）

- [x] **P3-1 缩进统一**：lane_postprocess / lane_image / traffic_light / udp_trust → `ruff format` 2 空格。
- [x] **P3-2 obstacle_postprocess.py:104-116**：NanoDet 网格坐标提为模块级常量。
- [x] **P3-3 amap_navi 死代码**：L1404-1407、L1593-1663 注释块、`except (OSError, Exception)` 冗余、防御性 getattr/hasattr。
- [x] **P3-4 SharedData.app_ip_ts** 在 `__init__` 显式声明。
- [x] **P3-5 测试 F821 清理**：39 处 `unittest.main()` → 删 `__main__` 块（pytest 唯一入口）。
- [x] **P3-6 lane_runner 缺依赖重启风暴缓解**：驻留循环（sleep 30）替代直接退出，单独提交。

---

## §5 流程加固（随 P0-1 一并落地）

1. **py_compile 冒烟**：`test_py311_compile_smoke.py`（23 文件）+ `c3_update.sh` §4 py_compile 清单补 desire_helper / radard / longcontrol / longitudinal_planner / lane_planner_2 / carrot_serv。
2. **ruff F821/F401 门禁**：P2-1/P3-5 清完存量后，提交前 `ruff check selfdrive/carrot selfdrive/controls --select F821,F401 --quiet` 必须为空。
3. **实车验证登记**：P1-1 合入后追加进《库斯途待实车验证》文档。

## §6 验证与部署矩阵

| 阶段 | 内容 | 环境 | 通过标准 |
|------|------|------|----------|
| 单元 | 各项 TDD 测试 + carrot 全量回归 | PC 3.11 venv，`--noconftest` 逐文件跑纯逻辑子集 | 全绿，0 F821 |
| 冒烟 | py_compile 全量 + ruff 门禁 | PC 3.11 | 无 SyntaxError / F821 |
| 设备 | scp 部署 → restart comma → on-device pytest → `ss -ulnp` 端口自检 | comma 3 | carrot_man 单实例、控制进程 running=True、无 MultiplePublishers |
| 实车 | P1-1 龙门架过滤复验 + 原有三项待验 | 车辆 | `[RADAR-OVERPASS]` 命中且无误滤前车 |

## §7 建议提交序列（每项独立 commit + push）

1. P0-1 + §5 门禁（含 py311 smoke 测试）
2. P2-1 + P2-2（carrot_man 小修）
3. P2-7（docs-only）
4. P1-2 → P1-3（amap_navi 数据健壮性）
5. P1-4 + P2-6（安全：删注入点 + 控制路径门槛，共用 udp_trust helper）
6. P2-3 → P2-4 → P2-5
7. P1-1（radard 键控重构，最大风险项放最后，RED 测试先行）
8. P2-8 + P3 批次
9. 全量回归 + 设备部署验证

## §8 执行记录（2026-11-30，commit 6bf96505..60646dc1）

- P0-1 / P2-1~P2-8 / P1-2 / P1-3 / P1-4 / P2-6 / P1-1 / P3-1~P3-6 全部完成并推送，每项独立 TDD 提交。
- ruff `--select F821` 全量清零（含 tests）；`test_py311_compile_smoke.py`（23 文件）+ c3_update.sh §4 py_compile 门禁生效。
- P1-1 需实车/回放复验（见《库斯途待实车验证》第 4 项）；P3-1 缩进统一后 mac 环境全量逐文件回归通过，唯一遗留为 test_amap_blinker_contract 的既有 openpilot 命名空间收集错误（mac 环境限制，设备不受影响）。
- 待办：设备部署（c3_update.sh 流程）+ 实车复验后关闭 P1-1。
