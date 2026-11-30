# 本地仓库与 mac-lan 仓库全量对比分析

- **对比时间**：2026-11-30
- **mac-lan 状态**：`/Users/yiyao/Documents/code/openpilot-ck89757`，分支 `cp-custo-amap`，`HEAD = 7293ded4`（工作区干净）
- **本地 Windows 状态**：`E:\code\cp-custo-amap`，分支 `cp-custo-amap`，`HEAD = 0466c07c`（基于 `7293ded4` 向前推进 7 个独立提交）

---

## 一、演进关系总览

本地仓库已通过 `git pull --rebase` 完全吸收 `mac-lan`（`6bf96505..7293ded4`）的全部 16 个提交，并在此基础上修复了 `mac-lan` 优化中引入的新缺陷及全盘 Code Review 标出的 P0–P3 隐患：

```
05f44af (前期基线)
   └──► 7293ded4 (mac-lan 当前 HEAD：Py3.11语法/安全加固/空值防崩/radard粗桶)
           ├──► 2534d34 修复 mac-lan 新引入 Bug：carrot_man multi-arg cloudlog + radard yRel=0 跨桶盲区
           ├──► 718d64b P0-1: carrot_functions e2eStopped 前车起步释放红灯/距离/防抖门控
           ├──► 31266f0 P0-2/P2-1: obstacle_postprocess 去+0.5偏移、NMS、形状防御、letterbox与FOV校准
           ├──► d65aa01 P1-1: amap_navi + vision_shadow 线程锁、JSON null容错、monotonic时钟
           ├──► dbb6b29 P1-2/P2-2: lane_runner obs异常隔离、分频复用、防空转 + lane_protocol None防御
           ├──► 51db4ea P2-2: traffic_light_fusion 常量复用、黄灯保守停车、左转保护、超时衰减
           └──► 0466c07 P3: cruise 去重与mph测试、installer 参数校验、dmonitoring 注释、测试纯pytest化
```

---

## 二、mac-lan 独有贡献（已全部合入本地）

`mac-lan`（`6bf96505..7293ded4`）主要聚焦于运行时稳定性与安全加固：
1. **Python 3.11 兼容性（`16c0670f`）**：修复 `selfdrive/controls/lib/desire_helper.py:1155` PEP 701 单引号嵌套 f-string 在 C3（Python 3.11.4）上的 `SyntaxError`，并新增 `test_py311_compile_smoke.py` 与 `c3_update.sh` 编译门禁。
2. **安全加固（`478e5d96`, `38754e3a`, `32967e4c`）**：
   - 删除 `carrot_serv._update_system_time`（`os.system` 注入点），`set_time` 增加时区白名单正则与 `/usr/share/zoneinfo` 校验及无 shell 执行。
   - `udp_trust.is_control_trusted` 限制远程授时仅允许回环或显式白名单 IP。
   - `log_monitor.py` 增加 `escape_html` 防存储型 XSS；`web_interface.py` 增加 `EXPORT_KEY_BLACKLIST` 过滤凭据键。
3. **空值与基础卫生（`79ca1377`, `316e025e`, `18b0c1a5`, `7697e9da`, `5ce87768`）**：
   - 修复 `amap_navi` `v_ego_m is None` 与 `RadarSpeedEstimator.update(None, None)`。
   - 修复 `carrot_man` 未定义 `debug_print`，`import traceback` 移至文件头。
   - `lane_runner` 抽取 `process_buffer` 并将 `nv12_to_rgb` 纳入 `try` 块。
   - 清理 39 处测试文件中的 `unittest.main()`（`F821`）并统一多处缩进。

---

## 三、本地相对 mac-lan 的增量优化与修复（`7293ded4..0466c07`）

### 1. 修复 mac-lan 新引入的 3 个问题
| 问题点 | mac-lan (`7293ded4`) | 本地仓库 (`0466c07`) |
| :--- | :--- | :--- |
| **`carrot_man.py` `cloudlog` 多参** | 5 处将 `print("...", x)` 机械改为 `cloudlog.info("...", x)`，运行时触发 `%` 格式化 `TypeError` | 全部改写为单字符串 f-string，`test_no_stdout_print_carrot.py` 新增 AST 强制校验 |
| **`radard.py` 跨 `yRel=0` 桶继承** | `_inherit_stable_count` 要求 `k[1] == key[1]`，目标 `yRel` 在 `0.0` 左右抖动时跨桶继承失败重置计数 | 放宽至 `abs(k[1] - key[1]) <= 1` 且 `abs(last_yRel - yrel) <= 0.6`，并补齐抖动回归用例 |
| **`lane_runner.py` 缺依赖驻留** | `main()` 只检查一次就 `while True: time.sleep(30)` 假重试死睡 | 循环内每 30s 真实重检 `check_runtime(MODEL_PATH)`，依赖就绪可自动进入运行 |

### 2. 补齐 mac-lan 未覆盖的 P0–P3 关键项
| 模块 | mac-lan (`7293ded4`) 现状 | 本地仓库 (`0466c07`) 改进 |
| :--- | :--- | :--- |
| **`carrot_functions.py`** | `e2eStopped` 起步仅判断 `vLead > 1.0 and dRel > 3.0`，红灯远车或单帧毛刺可误释放 | 提取 `_should_release_e2e_stopped_for_lead`，增加距离上限、红灯/Mode 1 门控与 3 帧防抖 |
| **`obstacle_postprocess.py`** | NanoDet 中心多 `+0.5` 偏移、缺 NMS、缺形状校验、无等比 letterbox、缺 `car`、`HALF_TAN_FOV=0.45` | 修正 `gx * stride`、加 `@lru_cache` priors、加形状防御与乱序安全 NMS、1928×1208 等比 letterbox、校准 `HALF_TAN_FOV=0.364` |
| **`amap_navi.py` + `vision_shadow.py`** | 4213 更新/重置无 `self._lock`；用 `time.time()` 限频；JSON `null` 丢整帧；漏重置 `obs_shadow_ts` | 持锁原子更新、锁外打日志；`time.monotonic()` 限频；字段独立容错；完整重置含 `obs_shadow_ts` |
| **`lane_runner.py` + `lane_protocol.py`** | `obs_session` 故障拖垮主 `lane.onnx`；`buf is None` 跳过 `rk.keep_time()` 忙等；双模型同步串行；`obs_dist=None` 报错 | `obs_session` 独立异常降级；`lane.onnx` 2Hz 分频复用 `_last_lanes`；修复空帧忙等与 `sock.close()`；`obs_dist=None` 空值防御 |
| **`traffic_light_fusion.py`** | 重复定义状态常量、缺黄灯态、左转绿灯冲突、无过期衰减 | 复用 `traffic_light.py` 常量、新增 `LIGHT_YELLOW = 4`、左转绿灯优先保护、3s `monotonic` 超时回退 |
| **规范与测试卫生** | `CODE_REVIEW_FIX_PLAN_V2.md` 放根目录；部分测试仍用 `unittest` 且有本机绝对路径硬编码 | 方案/分析均落盘 `docs/`；相关测试转纯 `pytest` + `TID251` 兼容；`cruise.py` 去重并补 `is_metric=False` 用例；`build_installer.py` 加空白/`\x00` 校验 |

---

## 四、双端测试与工具链对比

- **mac-lan（`/tmp/ck_venv/bin/pytest`，Python 3.11）**：
  - 逐个执行新增 10 文件（34 passed）与 5 个契约文件（53 passed）可通过；
  - 整目录运行 `pytest selfdrive/carrot/tests/` 报 **16 collection errors**（历史文件注入假 `numpy`/`openpilot` 污染进程）；
  - 未安装 `ruff`，无法验证 `TID251`/语法规则。
- **本地 Windows（Python 3.15，`--noconftest` 隔离验证）**：
  - 本轮重点覆盖的 **15 个测试套件**实测 **102 passed, 1 skipped**（跳过项为需设置 `INSTALLER_TEMPLATE_PATH` 的真实模板）。
- **最终闭环建议**：
  - 将本地 `0466c07` + 本分析文档推送至 `origin/cp-custo-amap`；
  - 让 `mac-lan` 执行 `git pull`，并在 C3 设备（`comma@192.168.3.243`）上同步运行完整 Python 3.11 `pytest` 与 `ruff` 检查。
