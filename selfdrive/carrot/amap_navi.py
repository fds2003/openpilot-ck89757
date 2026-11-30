import json
import os
import time
import threading
import socket
import fcntl
import struct
import queue
import collections
import cereal.messaging as messaging
from openpilot.common.realtime import Ratekeeper
from openpilot.system.hardware import PC
from openpilot.selfdrive.carrot.config import UnifiedParams
from openpilot.selfdrive.controls.lib.rear_gate import calculate_rear_ttc
from openpilot.selfdrive.carrot.udp_trust import evaluate as udp_trust_evaluate, parse_allowed
from openpilot.selfdrive.carrot.traffic_light import BRIDGE_TL_PORT, state_from_wire
from openpilot.selfdrive.carrot.vision_shadow import apply_lane_shadow_payload, reset_lane_shadow
from openpilot.common.swaglog import cloudlog

BLINKER_NONE = 0
BLINKER_LEFT = 1
BLINKER_RIGHT = 2
BLINKER_BOTH = 3

DT_BROADCAST = 0.1

class RadarSpeedEstimator:
  """
  升级版鲁棒跳变过滤器（单位：mm 输入 / ms 时间戳，输出 m/s）
  """

  def __init__(self, max_acc=4.0, smooth_n=5, lost_timeout_ms=500):
    self.last_dist_m = None
    self.last_t_ms = None
    self.last_speed = None   # 修改：初始化由 0.0 改为 None，更合理
    self.max_acc = max_acc  # m/s²
    self.smooth_n = smooth_n
    self.speed_hist = collections.deque(maxlen=smooth_n)
    self.lost_timeout_ms = lost_timeout_ms # 修改点：新增丢失超时参数

  def update(self, dist_mm, t_ms):
    # P1-3: 缺失帧不参与估计（原实现 None 参与减法 TypeError）
    if dist_mm is None and t_ms is None:
      return None
    if t_ms is None:
      return None  # 有距离无时间戳：无法计算 dt，丢弃该帧
    # 处理"距离丢失"逻辑
    if dist_mm is None:
      # 没有历史数据 -> 无法产生速度
      if self.last_t_ms is None:
        return None

      # 距离丢失但未超过超时 -> 保持上一帧速度
      if t_ms - self.last_t_ms < self.lost_timeout_ms:
        return self.last_speed   # 关键改动：不立刻恢复为 None

      # 距离丢失超过超时，真正重置速度
      self.last_dist_m = None
      self.last_t_ms = None
      self.last_speed = None
      self.speed_hist.clear()
      return None

    # 转米
    dist_m = dist_mm / 1000.0

    # 第一帧
    if self.last_dist_m is None or self.last_t_ms is None:
      self.last_dist_m = dist_m
      self.last_t_ms = t_ms
      self.last_speed = 0.0
      self._update_hist(0.0)
      return None

    # 时间差
    dt_ms = t_ms - self.last_t_ms
    if dt_ms <= 0:
      return self.last_speed  # 时间异常，保留上次速度

    dt = dt_ms / 1000.0
    raw_speed = (dist_m - self.last_dist_m) / dt

    # 加速度限制
    allowed_dv = self.max_acc * dt
    low = self.last_speed - allowed_dv
    high = self.last_speed + allowed_dv
    filtered_speed = min(max(raw_speed, low), high)

    # 保存状态
    self.last_dist_m = dist_m
    self.last_t_ms = t_ms
    self.last_speed = filtered_speed
    return self._update_hist(filtered_speed)

  def _update_hist(self, speed):
    """滑动平均（只对非 None 值），deque(maxlen) 自动弹出最旧元素"""
    self.speed_hist.append(speed)
    return sum(self.speed_hist) / len(self.speed_hist)

class SharedData:
  def __init__(self):
    #=============共享数据（来自amap_navi）=============
    #盲区信号
    self.left_lane = 0 #车道线类型
    self.right_lane = 0
    self.left_lane_blind = 0 #车道线阻止变道
    self.right_lane_blind = 0
    self.left_blind = False #摄像头盲区信号
    self.right_blind = False
    self.lidar_lblind = False #雷达盲区信号
    self.lidar_rblind = False
    self.lidar_lfblind = False #雷达盲区信号
    self.lidar_lbblind = False
    self.lidar_rfblind = False
    self.lidar_rbblind = False
    self.lidar_car_lblind = False #车身雷达盲区
    self.lidar_car_rblind = False #车身雷达盲区
    self.lf_drel = {} #雷达左前车距离
    self.lb_drel = {} #雷达左后车距离
    self.rf_drel = {} #雷达右前车距离
    self.rb_drel = {} #雷达右后车距离
    self.lf_xrel = {} #雷达左前车距离
    self.lb_xrel = {} #雷达左后车距离
    self.rf_xrel = {} #雷达右前车距离
    self.rb_xrel = {} #雷达右后车距离
    self.lidar_l = False
    self.lidar_r = False
    self.camera_l = False
    self.camera_r = False
    self.lf_vrel = None #雷达左前车相对速度
    self.lb_vrel = None #雷达左后车相对速度
    self.rf_vrel = None #雷达右前车相对速度
    self.rb_vrel = None #雷达右后车相对速度
    self.op_blocked = False
    self.road_blocked = False

    self.main_lf_xrel = None
    self.main_lb_xrel = None
    self.main_rf_xrel = None
    self.main_rb_xrel = None

    self.main_lf_drel = None
    self.main_lb_drel = None
    self.main_rf_drel = None
    self.main_rb_drel = None

    #客户端控制命令
    self.cmd_index = -1
    self.remote_cmd = ""
    self.remote_arg = ""
    self.overtake_mode = 1 # 0:激进, 1:常规, 2:保守
    #红绿灯（adbridge 4215）
    self.traffic_state = 0
    self.traffic_state_ts = 0.0
    self.traffic_light_cd = -1
    self.behind_ttc = 0.0 # 后方时距；0.0 = 无效/缺失哨兵，desire_helper 一律阻断变道
    self.driver_steering = False # 驾驶员主动转向标志（扭矩与转角反向），供车机接管检测
    self.app_ip = None # 车机IP
    self.ext_blinker = BLINKER_NONE # 外挂控制器转向灯状态
    self.ext_state = 0  # 外挂控制器的数量
    self.blinker_ctrl = BLINKER_NONE

    #=============共享数据（desire_helper）=============
    self.leftFrontBlind = None
    self.rightFrontBlind = None

    # =============共享数据（carrotMan）=============
    self.roadcate = None
    self.lat_a = None
    self.max_curve = None

    # =============共享数据（carState）=============
    self.carState = False
    self.standstill = False
    self.v_ego_kph = None
    self.v_cruise_kph = None
    self.v_ego_m = None
    self.vEgo = None
    self.aEgo = None
    self.steer_angle = None
    self.gas_press = None
    self.break_press = None
    self.engaged = None
    self.cruise_valid = None
    self.cruise_enable = None
    self.selfdrive_active = None
    self.left_blindspot = None
    self.right_blindspot = None

    self.showDebugLog = 0
    # 视觉小模型影子观测（只记录，不接入控车）
    self.obs_right_shadow = False
    self.obs_dist_shadow = 0.0
    self.obs_cls_shadow = ""
    self.obs_shadow_ts = 0.0
    self.obs_shadow_log_ts = 0.0

def round1(x):
  return round(float(x), 1)
def round2(x):
  return round(float(x), 2)


def parse_remote_command(json_obj, shared_data, now=None):
  """解析车机指令（P1-4：index=0 是车机重启后首条指令的合法序号，
  不得因 falsy 判断被丢弃——显式 `if "index" in json_obj` 取键）。

  单调 seq 去重 + CANCEL 映射 + SPEED_LIMIT 速度提取 + OVERTAKE 参数钳位。
  调用方（_update_command）负责 app_ip 校验与加锁；测试直连本函数复用
  生产逻辑，杜绝抄写副本语义漂移。
  """
  if now is None:
    now = time.time()
  raw_idx = json_obj["index"] if "index" in json_obj else json_obj.get("seq")
  try:
    idx = int(raw_idx)
  except (TypeError, ValueError):
    idx = None
  if now - getattr(shared_data, "last_cmd_time", 0.0) > 10.0:
    shared_data.cmd_index = -1  # 超过 10 秒无指令，允许车机重启重置序号
  shared_data.last_cmd_time = now

  if idx is not None and (idx > shared_data.cmd_index or shared_data.cmd_index == -1):
    shared_data.cmd_index = idx  # 单调递增，旧包/重放包不转发
    if "cmd" in json_obj:
      c = json_obj.get("cmd")
      shared_data.remote_cmd = "CANCEL" if c == "CANCEL_LANE_CHANGE" else c
      if c == "SPEED_LIMIT":
        # 速度值优先取 v_cruise；兼容旧格式时 arg 必须是可解析的十进制数，绝不把车道码当速度
        v = json_obj.get("v_cruise", json_obj.get("arg", ""))
        try:
          shared_data.remote_arg = str(int(float(v)))
        except (TypeError, ValueError):
          shared_data.remote_arg = ""
      else:
        shared_data.remote_arg = json_obj.get("direction") or json_obj.get("arg")
    raw = json_obj.get("param", json_obj.get("overtake_mode", None))
    if raw is not None:
      try:
        r = int(raw)
        if r in (0, 1, 2):
          shared_data.overtake_mode = r
      except (TypeError, ValueError):
        pass

# =======================================================================================
# Q-3: capnp 字段统一适配层
# capnp schema 字段运行时存在性跨版本不确定，原先散落全文的 hasattr 防御调用
# 收敛到本层：hasattr 只出现在适配器内部，内部代码读确定类型的 dataclass。
# 单位保持原样（raw 存 capnp 原始值），int()/×3.6 换算留在调用点（协议单位不进适配器）。
# 缺失字段用 None 哨兵区分"不存在"与"值为 0"，保证调用点按 None 跳过 → 协议帧键缺席行为不变。
# =======================================================================================
from dataclasses import dataclass

@dataclass
class LeadState:
  """radarState 单侧前车（capnp leadOne/leadLeft/leadRight）适配。

  raw 单位：d_rel 米、v_lead/v_rel m/s、a_rel m/s²。
  字段 None = capnp 对象未提供该属性（调用点据此跳过，保持键缺席）。
  """
  status: bool = False
  d_rel: object = None
  v_lead: object = None
  v_rel: object = None
  a_rel: object = None

def parse_lead(raw) -> LeadState:
  """capnp leadX 适配器：hasattr 只在此出现。raw 为 capnp 对象或 None。

  逐字段 getattr 缺省 None（保留"字段缺失"信息），status 缺省 False。
  """
  if raw is None:
    return LeadState()
  status = getattr(raw, 'status', False)
  return LeadState(
    status=bool(status),
    d_rel=getattr(raw, 'dRel', None),
    v_lead=getattr(raw, 'vLead', None),
    v_rel=getattr(raw, 'vRel', None),
    a_rel=getattr(raw, 'aRel', None),
  )

@dataclass
class CarStateData:
  """carState capnp 适配。字段 None = capnp 未提供（调用点跳过，共享数据保持默认）。"""
  standstill: object = None
  v_ego_cluster: object = None
  v_cruise: object = None
  v_ego: object = None
  a_ego: object = None
  steering_angle_deg: object = None
  steering_torque_eps: object = None
  gas_pressed: object = None
  brake_pressed: object = None
  cruise_present: bool = False   # capnp cruiseState 对象是否存在（原 hasattr 门控）
  cruise_enabled: object = None
  cruise_available: object = None
  left_blindspot: object = None
  right_blindspot: object = None

def parse_car_state(raw) -> CarStateData:
  """capnp carState 适配器：hasattr 只在此出现。raw 为 capnp 对象或 None。

  cruiseState 为嵌套 capnp 对象：cruise_present 记录其存在性（等价原 hasattr 门控），
  存在时再读 enabled/available；缺失时 cruise_* 保持 None。
  """
  if raw is None:
    return CarStateData()
  cruise = getattr(raw, 'cruiseState', None)
  return CarStateData(
    standstill=getattr(raw, 'standstill', None),
    v_ego_cluster=getattr(raw, 'vEgoCluster', None),
    v_cruise=getattr(raw, 'vCruise', None),
    v_ego=getattr(raw, 'vEgo', None),
    a_ego=getattr(raw, 'aEgo', None),
    steering_angle_deg=getattr(raw, 'steeringAngleDeg', None),
    steering_torque_eps=getattr(raw, 'steeringTorqueEps', None),
    gas_pressed=getattr(raw, 'gasPressed', None),
    brake_pressed=getattr(raw, 'brakePressed', None),
    cruise_present=(cruise is not None),
    cruise_enabled=(getattr(cruise, 'enabled', None) if cruise is not None else None),
    cruise_available=(getattr(cruise, 'available', None) if cruise is not None else None),
    left_blindspot=getattr(raw, 'leftBlindspot', None),
    right_blindspot=getattr(raw, 'rightBlindspot', None),
  )

def resolve_standstill(cs_standstill, v_ego_m):
  """standstill 缺失帧的兜底判定（P1-2）。

  capnp standstill 字段缺失时按 v_ego_m 推断；v_ego_m 未知(None)按静止处理
  （fail-safe：抑制侧向盲区检测，未知速度不放行）。原实现直接比较
  v_ego_m < 0.1，在 v_ego_m 为 None 时 TypeError 炸 _data_deal_thread。
  """
  if cs_standstill is not None:
    return cs_standstill
  if v_ego_m is None:
    return True
  return v_ego_m < 0.1


class AmapNaviServ:
  def __init__(self):
    self.shared_data = SharedData() #new
    self.params = UnifiedParams()
    # Q-7: UDP 解析路径 malformed 包计数（JSONDecodeError/UnicodeDecodeError 累加）
    self._malformed_count = 0
    # TODO(19号Q-9): carState 订阅已被上游 carrot_man 的 update_navi_carstate(self.sm) 取代（carrot_man 自身订阅 carState 并经共享 SharedData 传递），此处不再需要；重新启用需在本 SubMaster 列表加回 carState 并恢复 update_navi_carstate 调用
    self.sm = messaging.SubMaster(['modelV2', 'selfdriveState', 'radarState', 'carrotMan'])
    self.pm = messaging.PubMaster(['amapNavi'])

    self.broadcast_ip = self.navi_get_broadcast_address() #广播地址
    self.broadcast_port = 4210 #广播端口
    self.listen_port = 4211 #监听地址
    self.lane_remote_port = 4212
    self.lane_port = 4213  # 监听地址
    self.navi_port = 7706        # C3 遥测【发送】目标 = 车机 PORT_TELEMETRY (7706)
    self.navi_remote_port = 7705  # C3 指令【接收】监听端口 = 车机 PORT_CONTROL (7705)
    self.traffic_light_port = BRIDGE_TL_PORT  # adbridge 红绿灯上行端口
    # S-4: 接收端绑定地址可配置。默认 0.0.0.0 以恢复车机跨主机通信；
    # 需要仅本机调试时可设 CARROT_BIND_HOST=127.0.0.1。
    # 源 IP 白名单仍然生效（_udp_trusted），但首次连接会自动学习。
    self.bind_host = os.environ.get("CARROT_BIND_HOST", "0.0.0.0")
    self.local_ip_address = ""  # 由 _data_deal_thread 在运行期解析为实际 wlan IP
    self._udp_source_whitelist = set()  # S-4: 同网段学习后的受信源 IP 集合
    self._udp_allowed_ips = set()       # S-4: CarrotUdpAllowedIps 显式白名单
    self._trust_local_ip = ""           # S-4: 用于同网段判定的本地 IP 缓存

    # Q-8: 客户端状态锁与数据队列内聚为实例属性（原模块级 lock/data_queue）
    self._lock = threading.Lock()
    self._data_queue = queue.Queue(5)  # maxsize=5，防 UDP 突发堆积

    self.clients = {}  # 保存多个客户端
    self.client_queues = {}  # {ip: Queue()}
    self.clients_copy = {}
    self.active_clients = {}
    self.client_active = {}  # 保存客户端活跃状态，防止 _clean_clients_thread 报 AttributeError
    now = time.time()
    self.blinker_alive = False
    self.blinker_time = now
    self.blinker_ctrl_alive = False
    self.blinker_ctrl_time = now
    self.lead_left_right = False

    self.leftFrontTarget = RadarSpeedEstimator()
    self.leftBehindTarget = RadarSpeedEstimator()
    self.rightFrontTarget = RadarSpeedEstimator()
    self.rightBehindTarget = RadarSpeedEstimator()

    self.min_front_drel_vego_time = 3.0
    self.min_front_vrel_vego_time = 3.0
    self.min_behind_drel_vego_time = 3.0
    self.min_behind_vrel_vego_time = 3.0
    self.lidarBsdDelayTime = 1.
    self.lidarFrontVDistTime = 3.
    self.lidarFrontVRelDistTime = 3.
    self.lidarBehindVDistTime = 3.
    self.lidarBehindVRelDistTime = 3.
    self.disableBlindSpot = False
    self.dynamicBlindRange = 0
    self.dynamicBlindDistance = 0
    self.stockBlinkerCtrl = 0
    self.atc_flag = False
    self.lf_object_detected_count = 0
    self.lb_object_detected_count = 0
    self.rf_object_detected_count = 0
    self.rb_object_detected_count = 0
    self.min_object_detected_count = int(-60.0 / DT_BROADCAST)  # 最小计时
    self.min_object_detected_count_thr = int(-2.0 / DT_BROADCAST)  # 判断是否无障碍的持续时间

    self.lf_object_detected = False
    self.lb_object_detected = False
    self.rf_object_detected = False
    self.rb_object_detected = False

    self.lf_side_object_detected = False
    self.lb_side_object_detected = False
    self.rf_side_object_detected = False
    self.rb_side_object_detected = False

    #实线消抖检测
    self.left_solid_detected_count = 0
    self.right_solid_detected_count = 0
    self.min_solid_detected_count_thr = int(-2.0 / DT_BROADCAST)  # 判断是否无实线的持续时间
    self.left_solid_detected = False
    self.right_solid_detected = False

    self.model_event_type = 0
    self.sec_count_down = 0
    self.frame = 0
    self.lane_online = False

    self.app_addr = None
    self.app_port = 4212

    threading.Thread(target=self.navi_broadcast_info).start()
    # TODO(19号Q-9): 旧 navi_comm_thread 已由 start_navi_comm() 拆出的多线程（_udp_recv_thread/_data_deal_thread/_lane_recv_thread 等）取代；重新启用需重新实现 navi_comm_thread
    self.start_navi_comm()

  def public_amap_navi(self):
    msg = messaging.new_message('amapNavi')
    msg.valid = True
    msg.amapNavi.leftBlind = ((8 if self.shared_data.left_lane_blind else 0) + (4 if self.shared_data.lidar_car_lblind else 0) +
                              (2 if self.shared_data.left_blind else 0) + (1 if self.shared_data.lidar_lblind else 0) +
                              (16 if self.shared_data.lidar_lfblind else 0) + (32 if self.shared_data.lidar_lbblind else 0))
    msg.amapNavi.rightBlind = ((8 if self.shared_data.right_lane_blind else 0) + (4 if self.shared_data.lidar_car_rblind else 0) +
                               (2 if self.shared_data.right_blind else 0) + (1 if self.shared_data.lidar_rblind else 0) +
                               (16 if self.shared_data.lidar_rfblind else 0) + (32 if self.shared_data.lidar_rbblind else 0))
    msg.amapNavi.leftLine = self.shared_data.left_lane
    msg.amapNavi.rightLine = self.shared_data.right_lane
    msg.amapNavi.lineValid = self.lane_online
    msg.amapNavi.leftDevice = ((2 if self.shared_data.camera_l else 0) + (1 if self.shared_data.lidar_l else 0))
    msg.amapNavi.rightDevice = ((2 if self.shared_data.camera_r else 0) + (1 if self.shared_data.lidar_r else 0))

    msg.amapNavi.lfDrelValid = 1 if (self.shared_data.main_lf_drel is not None) else 0
    msg.amapNavi.lbDrelValid = 1 if (self.shared_data.main_lb_drel is not None) else 0
    msg.amapNavi.rfDrelValid = 1 if (self.shared_data.main_rf_drel is not None) else 0
    msg.amapNavi.rbDrelValid = 1 if (self.shared_data.main_rb_drel is not None) else 0
    msg.amapNavi.lfDrel = 0 if (self.shared_data.main_lf_drel is None) else int(round(self.shared_data.main_lf_drel/100))
    msg.amapNavi.lbDrel = 0 if (self.shared_data.main_lb_drel is None) else int(round(self.shared_data.main_lb_drel/100))
    msg.amapNavi.rfDrel = 0 if (self.shared_data.main_rf_drel is None) else int(round(self.shared_data.main_rf_drel/100))
    msg.amapNavi.rbDrel = 0 if (self.shared_data.main_rb_drel is None) else int(round(self.shared_data.main_rb_drel/100))
    msg.amapNavi.overtakeMode = self.shared_data.overtake_mode
    # P1-5/P2-1: TTC 计算收敛至 rear_gate.calculate_rear_ttc（生产单一实现，
    # 语义注释随函数迁移；净空裁决与 0.0 失效哨兵行为不变）
    ttc = calculate_rear_ttc(
      self.shared_data.main_lb_drel, self.shared_data.lb_vrel,
      self.shared_data.main_rb_drel, self.shared_data.rb_vrel,
      self.shared_data.lidar_l and self.shared_data.lidar_r)
    self.shared_data.behind_ttc = ttc
    msg.amapNavi.lidarBehindVdistTime = float(ttc)

    self.pm.send('amapNavi', msg)

  def left_blindspot(self, snap=None):
    if snap is not None:
      return (snap["left_blind"] or snap["lidar_lblind"] or snap["left_lane_blind"]
              or snap["lidar_lfblind"] or snap["lidar_lbblind"])
    with self._lock:
      sd = self.shared_data
      return (sd.left_blind or sd.lidar_lblind or sd.left_lane_blind
              or sd.lidar_lfblind or sd.lidar_lbblind)

  def right_blindspot(self, snap=None):
    if snap is not None:
      return (snap["right_blind"] or snap["lidar_rblind"] or snap["right_lane_blind"]
              or snap["lidar_rfblind"] or snap["lidar_rbblind"])
    with self._lock:
      sd = self.shared_data
      return (sd.right_blind or sd.lidar_rblind or sd.right_lane_blind
              or sd.lidar_rfblind or sd.lidar_rbblind)

  def _capnp_list_to_list(self, capnp_list, max_items=None):
    """将capnp列表转换为Python列表"""
    if capnp_list is None:
      return []
    try:
      result = [float(x) for x in capnp_list]
      if max_items is not None:
          return result[:max_items]
      return result
    except (TypeError, AttributeError):
      return []

  def update_param(self):
    if self.frame % 100 == 0:
      try:
        raw_allowed = self.params.get("CarrotUdpAllowedIps")
      except Exception:
        raw_allowed = os.environ.get("CARROT_UDP_ALLOWED_IPS", "")
      self._udp_allowed_ips = parse_allowed(raw_allowed)
      self.lidarBsdDelayTime = self.params.get_int("LidarBsdDelayTime") * 0.1
      self.lidarFrontVDistTime = self.params.get_int("LidarFrontVDistTime") * 0.1
      self.lidarFrontVRelDistTime = self.params.get_int("LidarFrontVRelDistTime") * 0.1
      self.lidarBehindVDistTime = self.params.get_int("LidarBehindVDistTime") * 0.1
      self.lidarBehindVRelDistTime = self.params.get_int("LidarBehindVRelDistTime") * 0.1
      self.min_front_drel_vego_time = self.lidarFrontVDistTime
      self.min_front_vrel_vego_time = self.lidarFrontVRelDistTime
      self.min_behind_drel_vego_time = self.lidarBehindVDistTime
      self.min_behind_vrel_vego_time = self.lidarBehindVRelDistTime
      self.min_object_detected_count_thr = int(-1 * self.lidarBsdDelayTime / DT_BROADCAST)
      self.min_solid_detected_count_thr = int(-0.1 * self.params.get_int("LaneLineDelayTime") / DT_BROADCAST)
      self.disableBlindSpot = self.params.get_bool("DisableBlindSpot")
      self.dynamicBlindRange = self.params.get_int("DynamicBlindRange")
      self.dynamicBlindDistance = self.params.get_int("DynamicBlindDistance")
      self.stockBlinkerCtrl = self.params.get_int("StockBlinkerCtrl")
      #new
    self.frame += 1

  #实线处理
  def solid_line_blind(self):
    #左侧实线
    if self.shared_data.left_lane >= 1: #车道线为实线
      self.left_solid_detected_count = 1
    else:
      self.left_solid_detected_count -= 1
      if self.left_solid_detected_count < self.min_object_detected_count:
        self.left_solid_detected_count = self.min_object_detected_count

    if self.left_solid_detected:
      if self.left_solid_detected_count <= self.min_object_detected_count_thr:
        self.left_solid_detected = False
    elif self.left_solid_detected_count > 0:
      self.left_solid_detected = True

    self.shared_data.left_lane_blind = self.left_solid_detected

    #右侧实线
    if self.shared_data.right_lane >= 1: #车道线为实线
      self.right_solid_detected_count = 1
    else:
      self.right_solid_detected_count -= 1
      if self.right_solid_detected_count < self.min_object_detected_count:
        self.right_solid_detected_count = self.min_object_detected_count

    if self.right_solid_detected:
      if self.right_solid_detected_count <= self.min_object_detected_count_thr:
        self.right_solid_detected = False
    elif self.right_solid_detected_count > 0:
      self.right_solid_detected = True

    self.shared_data.right_lane_blind = self.right_solid_detected

  # 动态盲区处理
  def lidar_object_blind(self):
    lf_blind_mask = False
    lb_blind_mask = False
    rf_blind_mask = False
    rb_blind_mask = False

    #动态调整盲区范围
    carrotMan = self.sm['carrotMan']
    modelV2 = self.sm['modelV2']
    meta = modelV2.meta

    atc_type = carrotMan.atcType
    #限制计算动态盲区宽度的车道宽度不小于1.2米
    laneWidthLeft = max(1.2, min(3.5, round(meta.laneWidthLeft, 1)))
    laneWidthRight = max(1.2, min(3.5, round(meta.laneWidthRight, 1)))

    atc_blinker_state = BLINKER_NONE
    turn_left_right = False
    fork_left_right = False
    fork_now = False
    atc_left_right = False

    #判断导航控制类型
    if atc_type in ["turn left", "turn right"]: #转弯请求
      atc_blinker_state = BLINKER_LEFT if "left" in atc_type else BLINKER_RIGHT
      turn_left_right = True
    elif atc_type in ["fork left", "fork right"]: #变道请求
      atc_blinker_state = BLINKER_LEFT if "left" in atc_type else BLINKER_RIGHT
      fork_left_right = True
    elif atc_type in ["fork left now", "fork right now"]: #立即变道请求
      atc_blinker_state = BLINKER_LEFT if "left" in atc_type else BLINKER_RIGHT
      fork_now = True
      fork_left_right = True
    elif atc_type in ["atc left", "atc right"]: #提前变道请求
      atc_blinker_state = BLINKER_LEFT if "left" in atc_type else BLINKER_RIGHT
      atc_left_right = True

    if fork_left_right or atc_left_right or turn_left_right:
      self.atc_flag = True
    else:
      self.atc_flag = False

    if self.dynamicBlindRange >= 1:
      # 动态限制激光雷达的盲区侧面范围和前后范围
      if (fork_left_right or atc_left_right or turn_left_right) and self.dynamicBlindRange >= 1: #导航时动态调整盲宽度和前后距离
        if self.shared_data.main_lf_xrel is not None and self.shared_data.main_lf_xrel > laneWidthLeft*1000.: #控测的目标侧面距离超过路宽，屏蔽盲区标志
          lf_blind_mask = True
        if self.shared_data.main_lb_xrel is not None and self.shared_data.main_lb_xrel > laneWidthLeft*1000.: #控测的目标侧面距离超过路宽，屏蔽盲区标志
          lb_blind_mask = True
        if self.shared_data.main_rf_xrel is not None and self.shared_data.main_rf_xrel > laneWidthRight*1000.: #控测的目标侧面距离超过路宽，屏蔽盲区标志
          rf_blind_mask = True
        if self.shared_data.main_rb_xrel is not None and self.shared_data.main_rb_xrel > laneWidthRight*1000.: #控测的目标侧面距离超过路宽，屏蔽盲区标志
          rb_blind_mask = True
        '''
        if fork_left_right:
          if atc_blinker_state == BLINKER_LEFT:
            if self.shared_data.main_lf_drel is not None and self.shared_data.main_lf_drel > 5000: #左前方大于5米
              lf_blind_mask = True
            if self.shared_data.main_lb_drel is not None and self.shared_data.main_lb_drel < -10000: #左后方大于10米
              lb_blind_mask = True
          elif atc_blinker_state == BLINKER_RIGHT:
            if self.shared_data.main_rf_drel is not None and self.shared_data.main_rf_drel > 5000: #右前方大于5米
              rf_blind_mask = True
            if self.shared_data.main_rb_drel is not None and self.shared_data.main_rb_drel < -10000: #右后方大于10米
              rb_blind_mask = True
        '''

      if self.dynamicBlindRange >= 2: #强制动态调整盲宽度
        if not lf_blind_mask:
          if self.shared_data.main_lf_xrel is not None and self.shared_data.main_lf_xrel > laneWidthLeft * 1000.:  # 控测的目标侧面距离超过路宽，屏蔽盲区标志
            lf_blind_mask = True
          if self.shared_data.main_lb_xrel is not None and self.shared_data.main_lb_xrel > laneWidthLeft * 1000.:  # 控测的目标侧面距离超过路宽，屏蔽盲区标志
            lb_blind_mask = True
        if not rf_blind_mask:
          if self.shared_data.main_rf_xrel is not None and self.shared_data.main_rf_xrel > laneWidthRight * 1000.:  # 控测的目标侧面距离超过路宽，屏蔽盲区标志
            rf_blind_mask = True
          if self.shared_data.main_rb_xrel is not None and self.shared_data.main_rb_xrel > laneWidthRight * 1000.:  # 控测的目标侧面距离超过路宽，屏蔽盲区标志
            rb_blind_mask = True

    #左前方
    if self.lf_object_detected and not lf_blind_mask and not self.shared_data.standstill:
      self.lf_object_detected_count = 1
    else:
      self.lf_object_detected_count -= 1
      if self.lf_object_detected_count < self.min_object_detected_count:
        self.lf_object_detected_count = self.min_object_detected_count

    if self.lf_side_object_detected:
      if self.lf_object_detected_count <= self.min_object_detected_count_thr:
        self.lf_side_object_detected = False
    elif self.lf_object_detected_count > 0:
      self.lf_side_object_detected = True

    #左后方
    if self.lb_object_detected and not lb_blind_mask and not self.shared_data.standstill:
      self.lb_object_detected_count = 1
    else:
      self.lb_object_detected_count -= 1
      if self.lb_object_detected_count < self.min_object_detected_count:
        self.lb_object_detected_count = self.min_object_detected_count

    if self.lb_side_object_detected:
      if self.lb_object_detected_count <= self.min_object_detected_count_thr:
        self.lb_side_object_detected = False
    elif self.lb_object_detected_count > 0:
      self.lb_side_object_detected = True

    #右前方
    if self.rf_object_detected and not rf_blind_mask and not self.shared_data.standstill:
      self.rf_object_detected_count = 1
    else:
      self.rf_object_detected_count -= 1
      if self.rf_object_detected_count < self.min_object_detected_count:
        self.rf_object_detected_count = self.min_object_detected_count

    if self.rf_side_object_detected:
      if self.rf_object_detected_count <= self.min_object_detected_count_thr:
        self.rf_side_object_detected = False
    elif self.rf_object_detected_count > 0:
      self.rf_side_object_detected = True

    #右后方
    if self.rb_object_detected and not rb_blind_mask and not self.shared_data.standstill:
      self.rb_object_detected_count = 1
    else:
      self.rb_object_detected_count -= 1
      if self.rb_object_detected_count < self.min_object_detected_count:
        self.rb_object_detected_count = self.min_object_detected_count

    if self.rb_side_object_detected:
      if self.rb_object_detected_count <= self.min_object_detected_count_thr:
        self.rb_side_object_detected = False
    elif self.rb_object_detected_count > 0:
      self.rb_side_object_detected = True

  def update_navi_carstate(self, sm):
    if sm.alive['carState']:  # and self.sm.updated['carState']:
      self.shared_data.carState = True
      carState = sm['carState']
      # Q-3: carState capnp 对象经 parse_car_state 适配，hasattr 收敛到适配层；
      # 字段 None = capnp 未提供 → 跳过（共享数据保持默认），与原先 hasattr 缺失分支等价。
      cs = parse_car_state(carState)
      if cs.standstill is not None:
        self.shared_data.standstill = cs.standstill
      else:
        # P1-2: v_ego_m 可能为 None（首帧/缺失字段），经纯函数判空兜底
        self.shared_data.standstill = resolve_standstill(cs.standstill, self.shared_data.v_ego_m)
      if cs.v_ego_cluster is not None:
        self.shared_data.v_ego_kph = int(cs.v_ego_cluster * 3.6 + 0.5)
      if cs.v_cruise is not None:
        self.shared_data.v_cruise_kph = cs.v_cruise
      if cs.v_ego is not None:
        self.shared_data.v_ego_m = cs.v_ego
        self.shared_data.vEgo = round1(cs.v_ego * 3.6)
      if cs.a_ego is not None:
        self.shared_data.aEgo = round(cs.a_ego, 1)
      if cs.steering_angle_deg is not None:
        self.shared_data.steer_angle = round(cs.steering_angle_deg, 1)
      # BUG-1：扭矩与转角方向相反 → 驾驶员主动抵抗 OP 转向（轻推接管检测）
      if cs.steering_torque_eps is not None and cs.steering_angle_deg is not None:
        torque = cs.steering_torque_eps
        angle = cs.steering_angle_deg
        self.shared_data.driver_steering = (
            abs(torque) > 0.5 and   # 忽略噪声扭矩
            (torque * angle < 0)     # 方向相反
        )
      else:
        self.shared_data.driver_steering = False
      if cs.gas_pressed is not None:
        self.shared_data.gas_press = cs.gas_pressed
      if cs.brake_pressed is not None:
        self.shared_data.break_press = cs.brake_pressed
      if cs.cruise_present:
        self.shared_data.engaged = cs.cruise_enabled
        self.shared_data.cruise_valid = cs.cruise_available
        self.shared_data.cruise_enable = cs.cruise_enabled
      # 盲区检测
      if cs.left_blindspot is not None:
        self.shared_data.left_blindspot = int(cs.left_blindspot)
      if cs.right_blindspot is not None:
        self.shared_data.right_blindspot = int(cs.right_blindspot)

  # =======================================================================================
  def start_navi_comm(self):
    threading.Thread(target=self._lane_recv_thread, daemon=True).start()
    """启动导航UDP通信线程"""
    threading.Thread(target=self._udp_recv_thread, daemon=True).start()
    # 启动清理客户端线程
    threading.Thread(target=self._clean_clients_thread, daemon=True).start()
    # 数据处理线程
    threading.Thread(target=self._data_deal_thread, daemon=True).start()
    # 新增: 5510 探针自动握手线程与 7705 控制指令接收线程
    threading.Thread(target=self._discovery_responder_thread, daemon=True).start()
    threading.Thread(target=self._headunit_cmd_recv_thread, daemon=True).start()
    threading.Thread(target=self._traffic_light_recv_thread, daemon=True).start()

  def _trust_local(self) -> str:
    ip = self.local_ip_address or self._trust_local_ip
    if not ip or ip.startswith("127."):
      try:
        ip = socket.gethostbyname(socket.gethostname())
      except Exception:
        ip = ""
    if not ip or ip.startswith("127."):
      try:
        ip = self.navi_get_local_ip()
        if ip.startswith("Error"):
          ip = ""
      except Exception:
        ip = ""
    self._trust_local_ip = ip
    return ip

  def _udp_trusted(self, ip) -> bool:
    """S-4: 默认仅允许回环/已学习/显式白名单；未配白名单时只学习同网段主机。"""
    trusted, learn = udp_trust_evaluate(
      ip, self._trust_local(), self._udp_source_whitelist, self._udp_allowed_ips)
    if learn:
      cloudlog.info(f"[S-4] UDP whitelist learning same-subnet source: {ip}")
      self._udp_source_whitelist.add(ip)
    elif not trusted:
      cloudlog.debug(f"[S-4] UDP rejected source: {ip}")
    return trusted

  def _discovery_responder_thread(self):
    """对齐车机 UdpDeviceDiscovery：车机 5510 -> 广播 4210，期望 resp=c3_pong"""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
      s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
      s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
      try:
        # S-4: 绑定地址由 CARROT_BIND_HOST 控制（默认 0.0.0.0）
        s.bind((self.bind_host, 4210))
      except Exception as e:
        cloudlog.info(f"Discovery bind 4210 error: {e}")
        return
      while True:
        try:
          data, addr = s.recvfrom(256)
          is_probe = (b"c3_ping" in data) or (b'"discover"' in data)
          if not is_probe:
            continue
          ip = addr[0]
          # S-4: 源 IP 白名单检查（首次学习 + 后续严格匹配）
          if not self._udp_trusted(ip):
            continue
          now = time.time()
          self.shared_data.app_ip = ip
          self.shared_data.app_ip_ts = now
          with self._lock:
            if ip not in self.clients:
              self.clients[ip] = {}
            self.clients[ip].update({
              "last_time": now,
              "last_seen": now,
              "alive": True,
              "device": "navi",
              "device_type": "navi",
              "port": self.broadcast_port,
            })
          c3_ip = ""
          try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s_tmp:
              s_tmp.connect((ip, 80))
              c3_ip = s_tmp.getsockname()[0]
          except Exception:
            c3_ip = ""
          resp = json.dumps({
            "resp": "c3_pong",
            "device": "comma3",
            "status": "ready",
            "device_id": "c3",
            "auth": True,
            "ip": c3_ip,
            "version": "openpilot-cp-custo"
          }).encode('utf-8')
          s.sendto(resp, (ip, addr[1]))
          if addr[1] != 5510:
            try:
              s.sendto(resp, (ip, 5510))
            except Exception:
              pass
        except Exception as e:
          time.sleep(0.2)

  def _headunit_cmd_recv_thread(self):
    """监听车机发送到 7705 端口的控制指令"""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
      s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
      try:
        # S-4: 绑定地址由 CARROT_BIND_HOST 控制（默认 0.0.0.0）
        s.bind((self.bind_host, self.navi_remote_port))
      except Exception as e:
        cloudlog.info(f"Cmd bind {self.navi_remote_port} error: {e}")
        return
      while True:
        try:
          data, addr = s.recvfrom(1024)
          # S-4: 源 IP 白名单检查
          if not self._udp_trusted(addr[0]):
            continue
          self._process_single_packet(data, addr)
        except Exception:
          time.sleep(0.05)
  def _traffic_light_recv_thread(self):
    """监听 adbridge 4215 红绿灯报文，写入 shared_data.traffic_state。"""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
      s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
      try:
        s.bind((self.bind_host, self.traffic_light_port))
      except Exception as e:
        cloudlog.info(f"traffic light bind {self.traffic_light_port} error: {e}")
        return
      while True:
        try:
          data, addr = s.recvfrom(512)
          if not self._udp_trusted(addr[0]):
            continue
          obj = json.loads(data.decode("utf-8", "ignore"))
          self.shared_data.traffic_state = state_from_wire(obj.get("tl"))
          self.shared_data.traffic_state_ts = time.time()
          try:
            self.shared_data.traffic_light_cd = int(obj.get("cd", -1))
          except (TypeError, ValueError):
            self.shared_data.traffic_light_cd = -1
        except Exception:
          time.sleep(0.01)

  #数据处理线程
  def _data_deal_thread(self):
    _clients = {}
    _active_clients = {}
    rk = Ratekeeper(20, print_delay_threshold=0.02) #50Hz

    while True:
      try:
        self.sm.update(0)
        self.update_param()  # 更新参数
        self.lidar_object_blind()
        self.solid_line_blind()

        #拷贝客户端列表（逐项浅拷贝，避免锁外超时逻辑直接修改共享子字典）
        with self._lock:
          _clients = {ip: dict(info) for ip, info in getattr(self, "clients", {}).items()}
        _active_clients = list(_clients.keys())

        #初始化变量
        lidar_l = lidar_r = camera_l = camera_r = False
        lidar_lblind = lidar_rblind = left_blind = right_blind = False
        lidar_lfblind = lidar_rfblind = lidar_lbblind = lidar_rbblind = False
        lidar_car_lblind = lidar_car_rblind = False

        if _active_clients: #存在有客户端
          # 遍历前清空旧数据
          with self._lock:
            for field in ["lb_drel", "rf_drel", "rb_drel", "lf_xrel", "lb_xrel", "rf_xrel", "rb_xrel", ]:
              getattr(self.shared_data, field).clear()

          left_lidar_id = right_lidar_id = 0
          # ====================遍历所有客户端的盲区状态和更新时间====================
          for ip, info in _clients.items():
            try:
              device_type = info.get("device", None)
              detect_side = info.get("detect_side", 0)

              if device_type is not None and (device_type == "lidar" or device_type == "camera"):  # 雷达或摄像头
                #设备是否在线标志
                if device_type == "lidar":
                  if (detect_side & 1) > 0: lidar_l = True
                  if (detect_side & 2) > 0: lidar_r = True
                if device_type == "camera":
                  if (detect_side & 1) > 0: camera_l = True
                  if (detect_side & 2) > 0: camera_r = True

                #检查数据是否超时
                if device_type == "lidar":
                  self.lidar_data_timeout(ip, info)
                if device_type == "camera":
                  self.camera_data_timeout(ip, info)

                # 获取盲区状态
                if info.get("lidar_lfblind", False):
                  lidar_lfblind = True
                if info.get("lidar_lbblind", False):
                  lidar_lbblind = True
                if info.get("lidar_lblind", False):
                  lidar_lblind = True

                  # 判断车身范围是否有障碍物
                  _lf_drel = info.get("lf_drel", None)
                  _lb_drel = info.get("lb_drel", None)
                  _lf_xrel = info.get("lf_xrel", None)
                  _lb_xrel = info.get("lb_xrel", None)
                  lf_limit_val = max(3000 + (_lb_drel if _lb_drel is not None else -2000), 1000)
                  if ((_lf_drel is not None and _lf_drel < lf_limit_val and _lf_xrel is not None and _lf_xrel < 1200) or
                    (_lb_drel is not None and _lb_drel > -2000 and _lb_xrel is not None and _lb_xrel < 1200)):  # 车头3米或车2米内有障碍(且侧面距离小于1.2m)
                    lidar_car_lblind = True

                if info.get("lidar_rfblind", False):
                  lidar_rfblind = True
                if info.get("lidar_rbblind", False):
                  lidar_rbblind = True
                if info.get("lidar_rblind", False):
                  lidar_rblind = True

                  # 判断车身范围是否有障碍物
                  _rf_drel = info.get("rf_drel", None)
                  _rb_drel = info.get("rb_drel", None)
                  _rf_xrel = info.get("rf_xrel", None)
                  _rb_xrel = info.get("rb_xrel", None)
                  lf_limit_val = max(3000 + (_rb_drel if _rb_drel is not None else -2000), 1000)
                  if ((_rf_drel is not None and _rf_drel < lf_limit_val and _rf_xrel is not None and _rf_xrel < 1200) or
                    (_rb_drel is not None and _rb_drel > -2000 and _rb_xrel is not None and _rb_xrel < 1200)):  # 车头3米或车2米内有障碍(且侧面距离小于1.2m)
                    lidar_car_rblind = True

                if info.get("left_blind", False):
                  left_blind = True
                if info.get("right_blind", False):
                  right_blind = True

                # 获取并保存雷达距离数据
                if (detect_side & 0x01) > 0:
                  self.shared_data.lf_drel[left_lidar_id] = info.get("lf_drel", None)
                  self.shared_data.lb_drel[left_lidar_id] = info.get("lb_drel", None)
                  self.shared_data.lf_xrel[left_lidar_id] = info.get("lf_xrel", None)
                  self.shared_data.lb_xrel[left_lidar_id] = info.get("lb_xrel", None)
                  left_lidar_id += 1

                if (detect_side & 0x02) > 0:
                  self.shared_data.rf_drel[right_lidar_id] = info.get("rf_drel", None)
                  self.shared_data.rb_drel[right_lidar_id] = info.get("rb_drel", None)
                  self.shared_data.rf_xrel[right_lidar_id] = info.get("rf_xrel", None)
                  self.shared_data.rb_xrel[right_lidar_id] = info.get("rb_xrel", None)
                  right_lidar_id += 1

            except Exception as e:
                cloudlog.info(f"deal client {ip} failed: {e}")
          # ===========================================================================

          # 更新雷达盲区状态
          if (0 == self.dynamicBlindRange and 0 == self.dynamicBlindDistance) or (1 == self.dynamicBlindRange and not self.atc_flag):
            self.shared_data.lidar_lblind = lidar_lblind
            self.shared_data.lidar_rblind = lidar_rblind
            self.shared_data.lidar_lfblind = lidar_lfblind
            self.shared_data.lidar_lbblind = lidar_lbblind
            self.shared_data.lidar_rfblind = lidar_rfblind
            self.shared_data.lidar_rbblind = lidar_rbblind
          else:
            self.shared_data.lidar_lblind = self.lf_side_object_detected or self.lb_side_object_detected
            self.shared_data.lidar_rblind = self.rf_side_object_detected or self.rb_side_object_detected
            self.shared_data.lidar_lfblind = self.lf_side_object_detected
            self.shared_data.lidar_lbblind = self.lb_side_object_detected
            self.shared_data.lidar_rfblind = self.rf_side_object_detected
            self.shared_data.lidar_rbblind = self.rb_side_object_detected

          #车身盲区和摄像头盲区
          self.shared_data.lidar_car_lblind = lidar_car_lblind
          self.shared_data.lidar_car_rblind = lidar_car_rblind
          self.shared_data.left_blind = left_blind
          self.shared_data.right_blind = right_blind

        #设备存在标志
        self.shared_data.lidar_l = lidar_l
        self.shared_data.lidar_r = lidar_r
        self.shared_data.camera_l = camera_l
        self.shared_data.camera_r = camera_r

        #发送消息
        self.public_amap_navi()

        rk.keep_time()

      except Exception as e:
        cloudlog.info(f"_data_deal_thread error: {e}")
        time.sleep(1)
  # ----------------------
  # LANE 接收线程（修改：初始化 client_active）
  # ----------------------
  def _lane_recv_thread(self):
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
      sock.settimeout(3)
      # S-4: 绑定地址由 CARROT_BIND_HOST 控制（默认 0.0.0.0）
      sock.bind((self.bind_host, self.lane_port))
      cloudlog.info("lane receive thread started...")
      while True:
        try:
          data, addr = sock.recvfrom(4096)
          ip, port = addr
          # S-4: 源 IP 白名单检查
          if not self._udp_trusted(ip):
            continue

          if not data:
            raise ConnectionError("_lane_recv_thread No data received")

          try:
            json_obj = json.loads(data.decode())
            # 响应类型
            if "resp" in json_obj:
              resp = json_obj.get("resp")
              if resp == "lane":
                self.lane_online = True
                apply_lane_shadow_payload(self.shared_data, json_obj, log_fn=cloudlog.info)
              #响应
              resp_msg = self.make_broadcast_message(self.lane_port, "lane")
              resp_dat = resp_msg.encode('utf-8')
              sock.sendto(resp_dat, addr)
            else:
              #响应
              resp_msg = self.make_broadcast_message(self.lane_port, "lane")
              resp_dat = resp_msg.encode('utf-8')
              sock.sendto(resp_dat, addr)
            if "device" in json_obj:
              device = json_obj.get("device")
              if device == "app":
                self.app_addr = addr
          except Exception as e:
            cloudlog.info(f"_lane_recv_thread: json error...: {e}")
            cloudlog.debug(f"{data!r}")

        except socket.timeout:
          reset_lane_shadow(self.shared_data)
          self.lane_online = False
          continue
        except Exception as e:
          cloudlog.info(f"lane recv error: {e}")
          time.sleep(1)

  # ----------------------
  # UDP 接收线程（修改：初始化 client_active）
  # ----------------------
  def _udp_recv_thread(self):
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
      sock.settimeout(10)
      # S-4: 绑定地址由 CARROT_BIND_HOST 控制（默认 0.0.0.0）
      sock.bind((self.bind_host, self.listen_port))
      cloudlog.info("UDP receive thread started...")
      while True:
        try:
          data, addr = sock.recvfrom(4096)
          ip, port = addr
          # S-4: 源 IP 白名单检查
          if not self._udp_trusted(ip):
            continue

          # 为新客户端创建队列和处理线程
          with self._lock:
            if ip not in self.client_queues:
              q = queue.Queue()
              self.client_queues[ip] = q
              if not hasattr(self, "client_active"):
                self.client_active = {}
              self.client_active[ip] = True
              threading.Thread(target=self._client_worker, args=(ip,), daemon=True).start()

            self.client_queues[ip].put((data, addr))
        except socket.timeout:
          continue
        except Exception as e:
          cloudlog.info(f"UDP recv error: {e}")
          time.sleep(1)

  # ----------------------
  # 每客户端数据处理线程（修改：支持主动退出）
  # ----------------------
  def _client_worker(self, ip):
    q = self.client_queues[ip]
    while True:
      try:
        # 使用超时获取，定期检查线程是否仍然活跃
        try:
          data, addr = q.get(timeout=1)
          self._process_single_packet(data, addr)
        except queue.Empty:
          # 检查线程是否需要退出
          with self._lock:
            if not self.client_active.get(ip, False):
              # 删除队列和标记
              del self.client_queues[ip]
              del self.client_active[ip]
              cloudlog.info(f"Client worker {ip} exiting (inactive).")
              break
      except Exception as e:
        cloudlog.info(f"Client worker {ip} error: {e}")

  # ----------------------
  # 单条数据解析与状态更新
  # ----------------------
  def _process_single_packet(self, data, addr):
    ip, port = addr
    now = time.time()
    with self._lock:
      old_info = self.clients.get(ip, {})

    try:
      json_obj = json.loads(data.decode())
      self._update_blinker(json_obj, ip, old_info, now)
      self._update_command(json_obj, ip)
      self._update_control(json_obj, ip, old_info, now)
      self._update_sensors(json_obj, ip, old_info, now)
      if (self.shared_data.showDebugLog & 32) > 0: cloudlog.debug(f"receive: {json_obj}")
    except (json.JSONDecodeError, UnicodeDecodeError):
      # Q-7: 坏包（解码失败/非 JSON）只计数后 return，不中断解析线程
      self._malformed_count += 1
      if self._malformed_count % 100 == 1:
        cloudlog.warning(f"amap_navi malformed packet from {ip} (count={self._malformed_count})")
    except KeyError as e:
      # Q-7: 解析成功但字段缺失 -> warning（带来源 IP）
      cloudlog.warning(f"amap_navi KeyError from {ip}: {e}")
    except Exception:
      # Q-7: 兜底 -> 完整 traceback，避免静默吞掉未知异常
      cloudlog.exception(f"amap_navi packet error from {ip}")

  # ----------------------
  # 控制命令
  # ----------------------
  def _update_control(self, json_obj, ip, old_info, now):
    if "ctrl" in json_obj:
      try:
        ctrl = json_obj.get("ctrl")
        if ctrl == "blinker":
          if "state" in json_obj:
            state = json_obj.get("state")  # 响应类型
            if state == "left":
              self.shared_data.blinker_ctrl = BLINKER_LEFT
              self.blinker_ctrl_alive = True
              self.blinker_ctrl_time = now
            elif state == "right":
              self.shared_data.blinker_ctrl = BLINKER_RIGHT
              self.blinker_ctrl_alive = True
              self.blinker_ctrl_time = now
            else:
              self.shared_data.blinker_ctrl = BLINKER_NONE
              self.blinker_ctrl_alive = False
              self.blinker_ctrl_time = now
      except Exception as e:
        cloudlog.info(f"Process json 'ctrl' error: {e}")
        cloudlog.debug(f"{json_obj!r}")

    #转向灯控制超时检测
    if self.blinker_ctrl_alive:
      if (now - self.blinker_ctrl_time) > 2.:
        self.shared_data.blinker_ctrl = BLINKER_NONE
        self.blinker_ctrl_alive = False
        self.blinker_ctrl_time = now

  # ----------------------
  # 更新转向灯状态
  # ----------------------
  def _update_blinker(self, json_obj, ip, old_info, now):
    if "blinker" not in json_obj:
      return
    val = json_obj.get("blinker")
    with self._lock:
      # 车机下发的是整数码（LaneAction.kt：1=左 / 2=右 / 0=关）；
      # 同时保留旧字符串协议（left/stockleft/right/stockright）兼容其他客户端。
      if val in ["left", "stockleft", 1, "1"]:
        self.shared_data.ext_blinker = BLINKER_LEFT
      elif val in ["right", "stockright", 2, "2"]:
        self.shared_data.ext_blinker = BLINKER_RIGHT
      else:
        self.shared_data.ext_blinker = BLINKER_NONE
      self.blinker_alive = True
      self.blinker_time = now


  # ----------------------
  # 更新客户端命令
  # ----------------------
  def _update_command(self, json_obj, ip):
    if self.shared_data.app_ip is not None and ip != self.shared_data.app_ip:
      return  # 拒绝热点内第三方注入；本机回环测试请在 fixture 中设置 app_ip
    with self._lock:
      parse_remote_command(json_obj, self.shared_data)

  # ----------------------
  # 更新雷达/摄像头盲区与距离数据
  # ----------------------
  def _update_sensors(self, json_obj, ip, old_info, now):
    # ---------- 局部变量定义 + 类型注解 ----------
    left_blind: bool | None = None
    right_blind: bool | None = None
    lidar_lblind: bool | None = None
    lidar_rblind: bool | None = None
    lidar_lfblind: bool | None = None
    lidar_rfblind: bool | None = None
    lidar_lbblind: bool | None = None
    lidar_rbblind: bool | None = None

    lf_drel: int | None = None
    lb_drel: int | None = None
    rf_drel: int | None = None
    rb_drel: int | None = None

    lf_xrel: int | None = None
    lb_xrel: int | None = None
    rf_xrel: int | None = None
    rb_xrel: int | None = None

    lf_drel_alive: bool = False
    lb_drel_alive: bool = False
    rf_drel_alive: bool = False
    rb_drel_alive: bool = False

    lf_xrel_alive: bool = False
    lb_xrel_alive: bool = False
    rf_xrel_alive: bool = False
    rb_xrel_alive: bool = False

    camera_data: bool = False
    lidar_data: bool = False
    dist_timems: int | None = None

    #设备类型
    device = json_obj.get("device", old_info.get("device", ""))

    # ---------- 数据解析 ----------
    try:
      if "resp" in json_obj:
        resp = json_obj.get("resp")  # 响应类型

        if resp == "overtake":
          # 通讯时间检查
          last_seen = old_info.get("last_seen", None)

        # 摄像头盲区信号
        if resp == "cam_blind":
          camera_data = True
          detect_side = json_obj.get("detect_side", 0)
          if "left_blind" in json_obj:
            left_blind = json_obj.get("left_blind")
          if "right_blind" in json_obj:
            right_blind = json_obj.get("right_blind")

        # 盲区雷达数据帧
        if resp == "blindspot":
          lidar_data = True
          lidar_id = int(json_obj.get("lidar_id", 0))  # 雷达编号
          detect_side = json_obj.get("detect_side", 0)  # 安装方向
          dist_timems = json_obj.get("dist_time", None)  # 数据时间戳
          try:
            dist_timems = int(dist_timems) if dist_timems is not None else None
          except (TypeError, ValueError):
            dist_timems = None
          if dist_timems is None:
            dist_timems = int(time.time() * 1000)  # P1-3: 缺失/非法时间戳用本地时钟兜底，保持滤波器连续
          lidar_lblind = json_obj.get("lidar_lblind")  # 左盲区信号
          lidar_rblind = json_obj.get("lidar_rblind")  # 右盲区信号
          lidar_lfblind = json_obj.get("lidar_lfblind")  # 左盲区信号
          lidar_rfblind = json_obj.get("lidar_rfblind")  # 右盲区信号
          lidar_lbblind = json_obj.get("lidar_lbblind")  # 左盲区信号
          lidar_rbblind = json_obj.get("lidar_rbblind")  # 右盲区信号

          #如果不是动态盲区（则立即更新盲区标志）
          if (0 == self.dynamicBlindRange and 0 == self.dynamicBlindDistance) or (1 == self.dynamicBlindRange and not self.atc_flag):
            if lidar_lblind is not None and lidar_lblind:
              self.shared_data.lidar_lblind = True
            if lidar_lfblind is not None and lidar_lfblind:
              self.shared_data.lidar_lfblind = True
            if lidar_lbblind is not None and lidar_lbblind:
              self.shared_data.lidar_lbblind = True
            if lidar_rblind is not None and lidar_rblind:
              self.shared_data.lidar_rblind = True
            if lidar_rfblind is not None and lidar_rfblind:
              self.shared_data.lidar_rfblind = True
            if lidar_rbblind is not None and lidar_rbblind:
              self.shared_data.lidar_rbblind = True

          # 将 drel/xrel 数据解析并标记 alive
          for f in ["lf_drel", "lb_drel", "rf_drel", "rb_drel", "lf_xrel", "lb_xrel", "rf_xrel", "rb_xrel"]:
            if f in json_obj:
              val: int = int(json_obj[f])
              if f.endswith("_drel"):
                if f == "lf_drel": lf_drel, lf_drel_alive = val, True
                if f == "lb_drel": lb_drel, lb_drel_alive = val, True
                if f == "rf_drel": rf_drel, rf_drel_alive = val, True
                if f == "rb_drel": rb_drel, rb_drel_alive = val, True
              else:
                if f == "lf_xrel": lf_xrel, lf_xrel_alive = val, True
                if f == "lb_xrel": lb_xrel, lb_xrel_alive = val, True
                if f == "rf_xrel": rf_xrel, rf_xrel_alive = val, True
                if f == "rb_xrel": rb_xrel, rb_xrel_alive = val, True

          # ---------- 主雷达速度计算 ----------
          if lidar_id == 0 or lidar_id == 1 or lidar_id == 2:
            if detect_side & 1:
              # 左前方
              if lidar_id == 0 or lidar_id == 1:
                if lf_drel is None: lf_drel = old_info.get("lf_drel", None)  # 距离数据消抖
                if lf_xrel is None: lf_xrel = old_info.get("lf_xrel", None)
                self.shared_data.main_lf_drel = lf_drel
                self.shared_data.main_lf_xrel = lf_xrel
              # 左后方
              if lidar_id == 0 or lidar_id == 2:
                if lb_drel is None: lb_drel = old_info.get("lb_drel", None)  # 距离数据消抖
                if lb_xrel is None: lb_xrel = old_info.get("lb_xrel", None)
                self.shared_data.main_lb_drel = lb_drel
                self.shared_data.main_lb_xrel = lb_xrel

              if lidar_id == 0:
                # 左前方和左后方距离均小于1米时
                lf_dreltmp = lf_drel if lf_drel is not None else 0.1
                lb_dreltmp = lb_drel if lb_drel is not None else 0.
                if lf_dreltmp <= 1000 and lb_dreltmp >= -1000 and lf_drel is not None and lb_drel is not None: #前后距离在1米内
                  pass
                else:
                  lf_dreltmp = lf_drel
                  lb_dreltmp = lb_drel
              else:
                lf_dreltmp = lf_drel
                lb_dreltmp = lb_drel

              if lidar_id == 0 or lidar_id == 1:
                #计算左前方速度
                self.shared_data.lf_vrel = self.leftFrontTarget.update(lf_dreltmp, dist_timems)
                #动态时距盲区判断
                self.lf_object_detected = self.is_side_object_risky(lf_dreltmp, self.shared_data.lf_vrel, self.shared_data.v_ego_m,
                                                                    self.min_front_vrel_vego_time, self.min_front_drel_vego_time)
              if lidar_id == 0 or lidar_id == 2:
                # 计算左后方速度
                self.shared_data.lb_vrel = self.leftBehindTarget.update(lb_dreltmp, dist_timems)
                #动态时距盲区判断
                self.lb_object_detected = self.is_side_object_risky(lb_dreltmp, self.shared_data.lb_vrel, self.shared_data.v_ego_m,
                                                                    self.min_behind_vrel_vego_time, self.min_behind_drel_vego_time)
            if detect_side & 2:
              # 右前方
              if lidar_id == 0 or lidar_id == 1:
                if rf_drel is None: rf_drel = old_info.get("rf_drel", None)  # 距离数据消抖
                if rf_xrel is None: rf_xrel = old_info.get("rf_xrel", None)
                self.shared_data.main_rf_drel = rf_drel
                self.shared_data.main_rf_xrel = rf_xrel
              # 右后方
              if lidar_id == 0 or lidar_id == 2:
                if rb_drel is None: rb_drel = old_info.get("rb_drel", None)  # 距离数据消抖
                if rb_xrel is None: rb_xrel = old_info.get("rb_xrel", None)
                self.shared_data.main_rb_drel = rb_drel
                self.shared_data.main_rb_xrel = rb_xrel

              if lidar_id == 0:
                # 右前方和右后方距离均小于1米时
                rf_dreltmp = rf_drel if rf_drel is not None else 0.1
                rb_dreltmp = rb_drel if rb_drel is not None else 0.
                if rf_dreltmp <= 1000 and rb_dreltmp >= -1000 and rf_drel is not None and rb_drel is not None: #前后距离在1米内
                  pass
                else:
                  rf_dreltmp = rf_drel
                  rb_dreltmp = rb_drel
              else:
                rf_dreltmp = rf_drel
                rb_dreltmp = rb_drel

              if lidar_id == 0 or lidar_id == 1:
                #计算右前方速度
                self.shared_data.rf_vrel = self.rightFrontTarget.update(rf_dreltmp, dist_timems)
                self.rf_object_detected = self.is_side_object_risky(rf_dreltmp, self.shared_data.rf_vrel, self.shared_data.v_ego_m,
                                                                    self.min_front_vrel_vego_time, self.min_front_drel_vego_time)
              if lidar_id == 0 or lidar_id == 2:
                # 计算右后方速度
                self.shared_data.rb_vrel = self.rightBehindTarget.update(rb_dreltmp, dist_timems)
                #动态时距盲区判断
                self.rb_object_detected = self.is_side_object_risky(rb_dreltmp, self.shared_data.rb_vrel, self.shared_data.v_ego_m,
                                                                    self.min_behind_vrel_vego_time, self.min_behind_drel_vego_time)

          # 通讯时间检查
          now = time.time()
          last_dis_timems = old_info.get("dis_timems", None)
          last_seen = old_info.get("last_seen", None)
    except Exception as e:
      cloudlog.info(f"Process json 'resp' error: {e}")
      cloudlog.debug(f"{json_obj!r}")

    if device == "lidar": #激光雷达
      try:
        # 若本次通讯无雷达数据，加载上次的数据
        if not lidar_data:
          if lf_drel is None: lf_drel = old_info.get("lf_drel", None)
          if lb_drel is None: lb_drel = old_info.get("lb_drel", None)
          if rf_drel is None: rf_drel = old_info.get("rf_drel", None)
          if rb_drel is None: rb_drel = old_info.get("rb_drel", None)
          if lf_xrel is None: lf_xrel = old_info.get("lf_xrel", None)
          if lb_xrel is None: lb_xrel = old_info.get("lb_xrel", None)
          if rf_xrel is None: rf_xrel = old_info.get("rf_xrel", None)
          if rb_xrel is None: rb_xrel = old_info.get("rb_xrel", None)

        # ---------- 上次雷达数据时间 ----------
        lf_drel_time = now if lf_drel_alive else old_info.get("lf_drel_time", now)
        lb_drel_time = now if lb_drel_alive else old_info.get("lb_drel_time", now)
        rf_drel_time = now if rf_drel_alive else old_info.get("rf_drel_time", now)
        rb_drel_time = now if rb_drel_alive else old_info.get("rb_drel_time", now)
        lf_xrel_time = now if lf_xrel_alive else old_info.get("lf_xrel_time", now)
        lb_xrel_time = now if lb_xrel_alive else old_info.get("lb_xrel_time", now)
        rf_xrel_time = now if rf_xrel_alive else old_info.get("rf_xrel_time", now)
        rb_xrel_time = now if rb_xrel_alive else old_info.get("rb_xrel_time", now)

        # ---------- 检测距离数据是否超时（1秒内无距离数据更新则清空） ----------
        if (now - lf_drel_time) > 1. and lf_drel is not None: lf_drel = None
        if (now - lb_drel_time) > 1. and lb_drel is not None: lb_drel = None
        if (now - rf_drel_time) > 1. and rf_drel is not None: rf_drel = None
        if (now - rb_drel_time) > 1. and rb_drel is not None: rb_drel = None
        if (now - lf_xrel_time) > 1. and lf_xrel is not None: lf_xrel = None
        if (now - lb_xrel_time) > 1. and lb_xrel is not None: lb_xrel = None
        if (now - rf_xrel_time) > 1. and rf_xrel is not None: rf_xrel = None
        if (now - rb_xrel_time) > 1. and rb_xrel is not None: rb_xrel = None

        # ---------- 超时重置逻辑（2秒内无盲区数据更新则清空） ----------
        lidar_lblind_time = old_info.get("lidar_lblind_time", now)
        lidar_rblind_time = old_info.get("lidar_rblind_time", now)
        lidar_lfblind_time = old_info.get("lidar_lfblind_time", now)
        lidar_rfblind_time = old_info.get("lidar_rfblind_time", now)
        lidar_lbblind_time = old_info.get("lidar_lbblind_time", now)
        lidar_rbblind_time = old_info.get("lidar_rbblind_time", now)

        if (now - lidar_lblind_time) > 2. and lidar_lblind is not None: lidar_lblind = False
        if (now - lidar_rblind_time) > 2. and lidar_rblind is not None: lidar_rblind = False
        if (now - lidar_lfblind_time) > 2. and lidar_lfblind is not None: lidar_lfblind = False
        if (now - lidar_rfblind_time) > 2. and lidar_rfblind is not None: lidar_rfblind = False
        if (now - lidar_lbblind_time) > 2. and lidar_lbblind is not None: lidar_lbblind = False
        if (now - lidar_rbblind_time) > 2. and lidar_rbblind is not None: lidar_rbblind = False

        # ---------- 更新客户端信息 ----------
        with self._lock:
          now = time.time()
          self.clients[ip] = {
            "port": int(json_obj.get("port", self.broadcast_port)),
            "last_seen": now,
            "device": device,
            "detect_side": json_obj.get("detect_side", old_info.get("detect_side", 0)),
            "dist_time": dist_timems, #数据时间
            # 盲区状态更新
            "lidar_lblind": lidar_lblind if lidar_lblind is not None else old_info.get("lidar_lblind", False),
            "lidar_rblind": lidar_rblind if lidar_rblind is not None else old_info.get("lidar_rblind", False),
            "lidar_lfblind": lidar_lfblind if lidar_lfblind is not None else old_info.get("lidar_lfblind", False),
            "lidar_rfblind": lidar_rfblind if lidar_rfblind is not None else old_info.get("lidar_rfblind", False),
            "lidar_lbblind": lidar_lbblind if lidar_lbblind is not None else old_info.get("lidar_lbblind", False),
            "lidar_rbblind": lidar_rbblind if lidar_rbblind is not None else old_info.get("lidar_rbblind", False),
            # 雷达距离更新
            "lf_drel": lf_drel, "lb_drel": lb_drel, "rf_drel": rf_drel, "rb_drel": rb_drel,
            "lf_xrel": lf_xrel, "lb_xrel": lb_xrel, "rf_xrel": rf_xrel, "rb_xrel": rb_xrel,
            # 盲区状态更新时间
            "lidar_lblind_time": now if lidar_lblind is not None else old_info.get("lidar_lblind_time", now),
            "lidar_rblind_time": now if lidar_rblind is not None else old_info.get("lidar_rblind_time", now),
            "lidar_lfblind_time": now if lidar_lfblind is not None else old_info.get("lidar_lfblind_time", now),
            "lidar_rfblind_time": now if lidar_rfblind is not None else old_info.get("lidar_rfblind_time", now),
            "lidar_lbblind_time": now if lidar_lbblind is not None else old_info.get("lidar_lbblind_time", now),
            "lidar_rbblind_time": now if lidar_rbblind is not None else old_info.get("lidar_rbblind_time", now),
            # 更新距离数据时间
            "lf_drel_time": lf_drel_time, "lb_drel_time": lb_drel_time,
            "rf_drel_time": rf_drel_time, "rb_drel_time": rb_drel_time,
            "lf_xrel_time": lf_xrel_time, "lb_xrel_time": lb_xrel_time,
            "rf_xrel_time": rf_xrel_time, "rb_xrel_time": rb_xrel_time,
          }
      except Exception as e:
        cloudlog.info(f"Process lidar device error: {e}")
        cloudlog.debug(f"{json_obj!r}")
    #摄像头
    elif device == "camera":
      try:
        # ---------- 超时重置逻辑（2秒内未收到盲区信号则清空） ----------
        l_blindspot_time = old_info.get("l_blindspot_time", now)
        r_blindspot_time = old_info.get("r_blindspot_time", now)

        if (now - l_blindspot_time) > 2. and left_blind is not None: left_blind = False
        if (now - r_blindspot_time) > 2. and right_blind is not None: right_blind = False

        # ---------- 更新客户端信息 ----------
        with self._lock:
          now = time.time()
          self.clients[ip] = {
            "port": int(json_obj.get("port", self.broadcast_port)),
            "last_seen": now,
            "device": device,
            "detect_side": json_obj.get("detect_side", old_info.get("detect_side", 0)),
            # 盲区状态更新(本次未更新则保留上次的)
            "left_blind": left_blind if left_blind is not None else old_info.get("left_blind", False),
            "right_blind": right_blind if right_blind is not None else old_info.get("right_blind", False),
            # 盲区状态更新时间
            "l_blindspot_time": now if left_blind is not None else old_info.get("l_blindspot_time", now),
            "r_blindspot_time": now if right_blind is not None else old_info.get("r_blindspot_time", now),
          }
      except Exception as e:
        cloudlog.info(f"Process camera device error: {e}")
        cloudlog.debug(f"{json_obj!r}")
    #其他
    else:
      # ---------- 更新客户端信息 ----------
      try:
        with self._lock:
          now = time.time()
          self.clients[ip] = {
            "port": int(json_obj.get("port", self.broadcast_port)),
            "last_seen": now,
            "device": device,
          }
      except Exception as e:
        cloudlog.info(f"Process other device error: {e}")
        cloudlog.debug(f"{json_obj!r}")

  def is_side_object_risky(self, drel_mm, vrel_mps, v_ego_mps,
                           time_horizon=3.0,
                           min_drel_scale=1.0):
    """
    侧向车辆未来距离风险评估（前方和后方通用）
    参数：
      drel_mm       : 当前相对距离（mm），前方为正，后方为负
      vrel_mps      : 相对速度（m/s），对方速度 - 本车速度
      v_ego_mps     : 本车速度（m/s）
      time_horizon  : 预测未来的时间窗，默认 3 秒
      min_drel_scale: 安全距离比例（drel < v * scale 判断），默认 1.0
    返回：
      True  = 未来存在潜在碰撞风险
      False = 安全
    """

    # 数据检查
    if drel_mm is None or vrel_mps is None or v_ego_mps is None:
      return False

    # 距离取米
    drel = abs(drel_mm) / 1000.0

    # 对方速度 = 本车速度 + 相对速度
    v_other = v_ego_mps + vrel_mps

    # closing_speed 为“未来距离缩小的速度”
    if drel_mm > 0:
      # 前方目标：风险来自我追它，所以 closing = max(v_ego - v_other, 0)
      closing_speed = max(v_ego_mps - v_other, 0.0)
      if min_drel_scale >= 0:
        danger_dist = max(v_ego_mps * min_drel_scale, 0)
      else:
        danger_dist = abs(min_drel_scale)
    else:
      # 后方目标：风险来自它追我，所以 closing = max(v_other - v_ego, 0)
      closing_speed = max(v_other - v_ego_mps, 0.0)
      if min_drel_scale >= 0:
        danger_dist = max(v_ego_mps * min_drel_scale, 0)
      else:
        danger_dist = abs(min_drel_scale)

    # 未来距离预测
    future_dist = drel - closing_speed * time_horizon #* 3

    # 判定规则：
    # 1) 未来距离过小（可调阈值 3~5m，我设成 4m)
    # 2) 当前距离小于速度比例阈值（如：d < v * 1.0）
    risk = (
      future_dist < danger_dist or
      drel < danger_dist
    )

    return risk

  '''
  def is_side_object_risky_debug(self,
                                 drel_mm,
                                 vrel_mps,
                                 v_ego_mps,
                                 time_horizon=3.0,
                                 min_drel_scale=1.0,
                                 tag="SIDE"):
    """
    带完整调试信息的侧向风险评估
    """

    cloudlog.info("\n==============================")
    cloudlog.info(f"[{tag}] is_side_object_risky")

    # ---------- 基础输入 ----------
    cloudlog.info(f"input drel_mm   : {drel_mm}")
    cloudlog.info(f"input vrel_mps  : {vrel_mps}")
    cloudlog.info(f"input v_ego_mps : {v_ego_mps}")

    if drel_mm is None or vrel_mps is None or v_ego_mps is None:
      cloudlog.info("invalid input -> risk = False")
      return False

    # ---------- 距离 ----------
    drel_m = drel_mm / 1000.0
    drel_abs = abs(drel_m)

    cloudlog.info(f"drel_m (signed) : {drel_m:.2f} m")
    cloudlog.info(f"drel_abs        : {drel_abs:.2f} m")

    # ---------- 速度 ----------
    v_other = v_ego_mps + vrel_mps
    cloudlog.info(f"v_other_mps     : {v_other:.2f} m/s")

    # ---------- 前 / 后 ----------
    if drel_mm > 0:
      pos = "FRONT"
      closing_speed = max(v_ego_mps - v_other, 0.0)
      danger_dist = max(v_ego_mps * min_drel_scale, 10)
    else:
      pos = "REAR"
      closing_speed = max(v_other - v_ego_mps, 0.0)
      danger_dist = max(v_ego_mps * min_drel_scale, 15)

    cloudlog.info(f"position        : {pos}")
    cloudlog.info(f"closing_speed   : {closing_speed:.2f} m/s")
    cloudlog.info(f"danger_dist     : {danger_dist:.2f} m")

    # ---------- 未来预测 ----------
    horizon = time_horizon * 3.0
    future_dist = drel_abs - closing_speed * horizon

    cloudlog.info(f"time_horizon    : {time_horizon:.2f} s")
    cloudlog.info(f"horizon_factor  : {horizon:.2f}")
    cloudlog.info(f"future_dist     : {future_dist:.2f} m")

    # ---------- 判定 ----------
    cond_future = future_dist < danger_dist
    cond_now = drel_abs < danger_dist

    cloudlog.info(f"cond_future     : {cond_future}")
    cloudlog.info(f"cond_now        : {cond_now}")

    risk = cond_future or cond_now

    cloudlog.info(f"FINAL RISK   : {risk}")
    cloudlog.info("==============================")

    return risk
  '''

  def camera_data_timeout(self, ip, info):
    now = time.time()
    # ---------- 超时重置逻辑（2秒内无盲区数据更新则清空） ----------
    l_blindspot_time = info.get("l_blindspot_time", now)
    r_blindspot_time = info.get("r_blindspot_time", now)

    if (now - l_blindspot_time) > 2. : info["left_blind"] = False
    if (now - r_blindspot_time) > 2. : info["right_blind"] = False

    #更新client的数据
    with self._lock:
      old_info = self.clients.get(ip, {})
      if old_info:
        self.clients[ip] = info

  def lidar_data_timeout(self, ip, info):
    now = time.time()
    # ---------- 上次雷达数据时间 ----------
    lf_drel_time = info.get("lf_drel_time", now)
    lb_drel_time = info.get("lb_drel_time", now)
    rf_drel_time = info.get("rf_drel_time", now)
    rb_drel_time = info.get("rb_drel_time", now)
    lf_xrel_time = info.get("lf_xrel_time", now)
    lb_xrel_time = info.get("lb_xrel_time", now)
    rf_xrel_time = info.get("rf_xrel_time", now)
    rb_xrel_time = info.get("rb_xrel_time", now)

    # ---------- 检测距离数据是否超时（1秒内无距离数据更新则清空） ----------
    if (now - lf_drel_time) > 1. : info["lf_drel"] = None
    if (now - lb_drel_time) > 1. : info["lb_drel"] = None
    if (now - rf_drel_time) > 1. : info["rf_drel"] = None
    if (now - rb_drel_time) > 1. : info["rb_drel"] = None
    if (now - lf_xrel_time) > 1. : info["lf_xrel"] = None
    if (now - lb_xrel_time) > 1. : info["lb_xrel"] = None
    if (now - rf_xrel_time) > 1. : info["rf_xrel"] = None
    if (now - rb_xrel_time) > 1. : info["rb_xrel"] = None

    # ---------- 超时重置逻辑（2秒内无盲区数据更新则清空） ----------
    lidar_lblind_time = info.get("lidar_lblind_time", now)
    lidar_rblind_time = info.get("lidar_rblind_time", now)
    lidar_lfblind_time = info.get("lidar_lfblind_time", now)
    lidar_rfblind_time = info.get("lidar_rfblind_time", now)
    lidar_lbblind_time = info.get("lidar_lbblind_time", now)
    lidar_rbblind_time = info.get("lidar_rbblind_time", now)

    if (now - lidar_lblind_time) > 2. : info["lidar_lblind"] = False
    if (now - lidar_rblind_time) > 2. : info["lidar_rblind"] = False
    if (now - lidar_lfblind_time) > 2. : info["lidar_lfblind"] = False
    if (now - lidar_rfblind_time) > 2. : info["lidar_rfblind"] = False
    if (now - lidar_lbblind_time) > 2. : info["lidar_lbblind"] = False
    if (now - lidar_rbblind_time) > 2. : info["lidar_rbblind"] = False

    # 更新client的数据
    with self._lock:
      old_info = self.clients.get(ip, {})
      if old_info:
        self.clients[ip] = info

  # ----------------------
  # 清理超过1秒未活跃客户端线程（修改：同时标记 worker 停止）
  # ----------------------
  def _clean_clients_thread(self):
    while True:
      try:
        now = time.time()
        with self._lock:
          active_clients = {}
          for c_ip, c_info in self.clients.items():
            try:
              if now - c_info["last_seen"] < 1.0:
                active_clients[c_ip] = c_info
            except KeyError:
              cloudlog.info(f"[Client Timeout] ip={c_ip}, last_seen missing, marked timeout")
              if c_ip in self.client_active:
                self.client_active[c_ip] = False

          for ip, info in self.clients.items():
            if ip not in active_clients and ip in self.client_active:
              last = info.get("last_seen", 0)
              dt = now - last
              cloudlog.info(f"[Client Timeout] ip={ip}, last_seen={last:.3f}, now={now:.3f}, dt={dt:.3f}s")
              self.client_active[ip] = False

          self.clients = active_clients

          if self.clients:
            ext_state = len(self.clients)
          else:
            ext_state = 0
            self.shared_data.ext_blinker = BLINKER_NONE
          if self.lane_online:
            ext_state += 1
          self.shared_data.ext_state = ext_state
      except (KeyError, RuntimeError, TypeError) as e:
        cloudlog.warning(f"[_clean_clients_thread] 预期异常: {e}")
      except Exception:
        cloudlog.exception("[_clean_clients_thread] 非预期异常（附栈追踪）")
      time.sleep(0.2)

  def navi_broadcast_info(self):
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    frame = 0
    rk = Ratekeeper(10, print_delay_threshold=0.03)
    broadcast_cnt = 0

    while True:
      try:
        # 修改: 获取当前活跃客户端
        with self._lock:
          self.clients_copy = {ip: dict(info) for ip, info in getattr(self, "clients", {}).items()}
          self.active_clients = list(self.clients_copy.keys())

        if frame % 20 == 0 or self.active_clients:
          try:
            if not PC:
              ip_address = socket.gethostbyname(socket.gethostname())
            else:
              ip_address = self.navi_get_local_ip()
            if ip_address != self.local_ip_address:
              self.local_ip_address = ip_address
              self.clients_copy = {}
              with self._lock:
                self.clients = {}  # 修改: 本地 IP 变化时清空客户端

            # 消息
            navi_msg = navi_dat = lidar_msg = lidar_dat = blinker_msg = blinker_dat = None

            if self.active_clients:
              if self.clients_copy:
                # 向所有客户端发送数据
                for ip, info in self.clients_copy.items():
                  try:
                    port_val = info.get("port", self.broadcast_port)
                    if port_val is not None:
                      port = int(port_val)
                    else:
                      port = self.broadcast_port
                    device_type = info.get("device", None)
                    detect_side = info.get("detect_side", None)

                    # 根据 device_type 做判断
                    if device_type == "overtake" or device_type == "navi":  # 超车或导航
                      if navi_msg is None:
                        navi_msg = self.make_navi_message()
                        navi_dat = navi_msg.encode('utf-8')
                      if navi_dat is not None:
                        sock.sendto(navi_dat, (ip, self.navi_port))
                        if (self.shared_data.showDebugLog & 32) > 0:
                          cloudlog.info(f"sendto {ip} (overtake): {navi_dat}")
                    elif (device_type == "lidar" or device_type == "camera") and ((frame % 3) == 0):  # 雷达模块
                      if lidar_msg is None:
                        lidar_msg = self.make_lidar_message()
                        lidar_dat = lidar_msg.encode('utf-8')
                      if lidar_dat is not None:
                        sock.sendto(lidar_dat, (ip, port))
                        if (self.shared_data.showDebugLog & 32) > 0:
                          cloudlog.info(f"sendto {ip} (lidar): {lidar_dat}")
                    elif ((frame + 3) % 2) == 0:  # 其他
                      if blinker_msg is None:
                        blinker_msg = self.make_blinker_message()
                        blinker_dat = blinker_msg.encode('utf-8')
                      if blinker_dat is not None:
                        sock.sendto(blinker_dat, (ip, port))
                        if (self.shared_data.showDebugLog & 32) > 0:
                          cloudlog.info(f"sendto {ip} (blinker): {blinker_dat}")
                  except Exception as e:
                    if (self.shared_data.showDebugLog & 32) > 0:
                      cloudlog.info(f"sendto {ip} failed: {e}")

            # 每2秒广播一次自己的ip和端口
            if frame % 20 == 0:
              broadcast_msg = self.make_broadcast_message(self.listen_port, "op")
              broadcast_dat = broadcast_msg.encode('utf-8')
              if self.broadcast_ip is None:
                self.broadcast_ip = self.navi_get_broadcast_address()
              if self.broadcast_ip is not None and broadcast_dat is not None:
                sock.sendto(broadcast_dat, (self.broadcast_ip, self.broadcast_port))
                broadcast_cnt += 1
                if (self.shared_data.showDebugLog & 32) > 0:
                  cloudlog.info(f"broadcasting: {self.broadcast_ip}:{self.broadcast_port},{broadcast_msg}")

              lane_broadcast_msg = self.make_broadcast_message(self.lane_port, "lane")
              lane_broadcast_dat = lane_broadcast_msg.encode('utf-8')
              if self.broadcast_ip is not None and lane_broadcast_dat is not None:
                sock.sendto(lane_broadcast_dat, (self.broadcast_ip, self.lane_remote_port))

              # 车机通过 UdpDeviceDiscovery(5510/4210) 发现 C3；此遗留 navi 广播
              # 发往车机未监听的端口，无人接收，已移除以避免误导与无效发包。

          except Exception as e:
            if (self.shared_data.showDebugLog & 32) > 0:
              cloudlog.info(f"##### navi_broadcast_error...: {e}")

        rk.keep_time()
        frame += 1
      except Exception as e:
        if (self.shared_data.showDebugLog & 32) > 0:
          cloudlog.info(f"navi_broadcast_info error...: {e}")
        time.sleep(1)

  def _shared_snapshot(self):
    """Q-1: 读路径锁内一次性快照。

    20Hz 写线程（_data_deal_thread）与 10Hz 读线程（make_*_message）共享
    self.shared_data 裸可变字段。裸读多字段时可能读到"半更新"帧。
    本方法在 self._lock 内把读路径实际读取的字段复制到局部 dict
    （dict 型字段浅拷贝，避免与写线程共享引用），调用方在锁外基于
    快照构建消息。快照只覆盖 3 个 make_*_message / _apply_cruise_state
    读取的字段，临界区保持极短，不拖慢写线程。
    """
    with self._lock:
      sd = self.shared_data
      s = {
        "carState": sd.carState,
        "vEgo": sd.vEgo, "aEgo": sd.aEgo, "steer_angle": sd.steer_angle,
        "driver_steering": sd.driver_steering,
        "gas_press": sd.gas_press, "break_press": sd.break_press,
        "engaged": sd.engaged,
        "left_blind": sd.left_blind, "right_blind": sd.right_blind,
        "lidar_lblind": sd.lidar_lblind, "lidar_rblind": sd.lidar_rblind,
        "left_lane_blind": sd.left_lane_blind, "right_lane_blind": sd.right_lane_blind,
        "lidar_lfblind": sd.lidar_lfblind, "lidar_rfblind": sd.lidar_rfblind,
        "left_blindspot": sd.left_blindspot, "right_blindspot": sd.right_blindspot,
        "behind_ttc": sd.behind_ttc,
        "lidar_lbblind": sd.lidar_lbblind, "lidar_rbblind": sd.lidar_rbblind,
        "lf_vrel": sd.lf_vrel, "rf_vrel": sd.rf_vrel,
        "lb_vrel": sd.lb_vrel, "rb_vrel": sd.rb_vrel,
        "leftFrontBlind": sd.leftFrontBlind, "rightFrontBlind": sd.rightFrontBlind,
        "lf_drel": dict(sd.lf_drel), "rf_drel": dict(sd.rf_drel),
        "lf_xrel": dict(sd.lf_xrel), "lb_xrel": dict(sd.lb_xrel),
        "rf_xrel": dict(sd.rf_xrel), "rb_xrel": dict(sd.rb_xrel),
        "main_lb_drel": sd.main_lb_drel, "main_rb_drel": sd.main_rb_drel,
        "lidar_l": sd.lidar_l, "lidar_r": sd.lidar_r,
        "camera_l": sd.camera_l, "camera_r": sd.camera_r,
        "roadcate": sd.roadcate, "lat_a": sd.lat_a, "max_curve": sd.max_curve,
        "op_blocked": sd.op_blocked, "road_blocked": sd.road_blocked,
        "v_cruise_kph": sd.v_cruise_kph, "v_ego_kph": sd.v_ego_kph,
        "cruise_valid": sd.cruise_valid, "selfdrive_active": sd.selfdrive_active,
        "blinker_ctrl": sd.blinker_ctrl,
      }
      return s

  def make_navi_message(self):
    snap = self._shared_snapshot()
    msg, isOnroad, _ = self._build_base_fields(snap)

    if isOnroad:
      #车辆状态（navi 版多带 vEgo/aEgo/steer/driver_steering/盲区，保留在此处）
      if snap["carState"]:
        if snap["vEgo"] is not None:
          msg["vego"] = snap["vEgo"]
        if snap["aEgo"] is not None:
          msg["aego"] = snap["aEgo"]
        if snap["steer_angle"] is not None:
          msg["steer_angle"] = snap["steer_angle"]
        # BUG-1：下发 driver_steering，车机接管检测依赖此字段（否则恒 false）
        msg["driver_steering"] = snap["driver_steering"]
        if snap["gas_press"] is not None:
          msg["gas_press"] = snap["gas_press"]
        if snap["break_press"] is not None:
          msg["brake_press"] = snap["break_press"]  # 对齐车机 CarrotTelemetryParser 的 brake_press
        if snap["engaged"] is not None:
          msg["engaged"] = snap["engaged"]
        # 盲区检测
        if not self.disableBlindSpot:
          if snap["left_blindspot"] is not None:
            msg["left_blindspot"] = snap["left_blindspot"]
          if snap["right_blindspot"] is not None:
            msg["right_blindspot"] = snap["right_blindspot"]
        else:
          msg["left_blindspot"] = False
          msg["right_blindspot"] = False

      # 与车机 CarrotTelemetryParser 对齐：后向 TTC 与后向盲区
      msg['lidar_behind_vdist_time'] = float(snap["behind_ttc"])  # 0.0 = 无效/缺失哨兵
      msg['lidar_lbblind'] = bool(snap["lidar_lbblind"])
      msg['lidar_rbblind'] = bool(snap["lidar_rbblind"])

      # 雷达数据
      if self.sm.alive['radarState']:# and self.sm.updated['radarState']:
        radar_state = self.sm['radarState']
        # 当前车道前车（Q-3: leadOne 经 parse_lead 适配，hasattr 收敛到适配层）
        lead = parse_lead(getattr(radar_state, 'leadOne', None))
        if lead.status:
          msg["lead1"] = True
          if lead.d_rel is not None:
            msg["drel"] = int(lead.d_rel)
          if lead.v_lead is not None:
            msg["vlead"] = int(lead.v_lead * 3.6)
          if lead.v_rel is not None:
            msg["vrel"] = int(lead.v_rel * 3.6)
          if lead.a_rel is not None:
            msg["lead_accel"] = lead.a_rel
        else:
          msg["lead1"] = False
        if not self.disableBlindSpot:
          # 左侧前车
          lead = parse_lead(getattr(radar_state, 'leadLeft', None))
          if lead.status:
            self.lead_left_right = True
            msg["l_lead"] = True
            if lead.d_rel is not None:
              msg["l_drel"] = int(lead.d_rel)
            if lead.v_lead is not None:
              msg["l_vlead"] = int(lead.v_lead * 3.6)
            if lead.v_rel is not None:
              msg["l_vrel"] = int(lead.v_rel * 3.6)
          else:
            msg["l_lead"] = False
          # 右侧前车
          lead = parse_lead(getattr(radar_state, 'leadRight', None))
          if lead.status:
            self.lead_left_right = True
            msg["r_lead"] = True
            if lead.d_rel is not None:
              msg["r_drel"] = int(lead.d_rel)
            if lead.v_lead is not None:
              msg["r_vlead"] = int(lead.v_lead * 3.6)
            if lead.v_rel is not None:
              msg["r_vrel"] = int(lead.v_rel * 3.6)
          else:
            msg["r_lead"] = False
        else:
          msg["l_lead"] = False
          msg["r_lead"] = False

      #前方激光雷达速度
      if snap["lf_vrel"] is not None:
        msg["lf_vrel"] = int(snap["lf_vrel"] * 3.6)
      if snap["rf_vrel"] is not None:
        msg["rf_vrel"] = int(snap["rf_vrel"] * 3.6)
      #后方激光雷达速度
      if snap["lb_vrel"] is not None:
        msg["lb_vrel"] = int(snap["lb_vrel"] * 3.6)
      if snap["rb_vrel"] is not None:
        msg["rb_vrel"] = int(snap["rb_vrel"] * 3.6)

      #前雷达盲区信号
      if snap["leftFrontBlind"] is not None:
        msg['l_front_blind'] = snap["leftFrontBlind"]
      if snap["rightFrontBlind"] is not None:
        msg['r_front_blind'] = snap["rightFrontBlind"]

      #雷达和摄像头盲区（兼容无参测试桩）
      try:
        msg['lidar_lblind'] = self.left_blindspot(snap)
        msg['lidar_rblind'] = self.right_blindspot(snap)
      except TypeError:
        msg['lidar_lblind'] = self.left_blindspot()
        msg['lidar_rblind'] = self.right_blindspot()

      #雷达距离数据
      # Q-6: lb_drel/rb_drel 由下方 M-13 main_* 覆盖逻辑统一负责，
      # 不参与 fields 循环（否则 idx==0 时写入的原始值要么被无条件覆盖、
      # 要么被 pop，是隐性死代码）。
      fields = ["lf_drel", "rf_drel", "lf_xrel", "lb_xrel", "rf_xrel", "rb_xrel"]
      # Q-1: 读快照内的 dict 副本（不再直接读 self.shared_data 的 dict）
      # 找出所有 field 的所有 lidar_id
      all_lidar_ids = set()
      for f in fields:
        all_lidar_ids.update(snap[f].keys())
      # 按索引顺序遍历
      for idx in sorted(all_lidar_ids):
        for field in fields:
          d = snap[field]
          if idx in d and d[idx] is not None:
            key = field if idx == 0 else f"{field}{idx}"
            msg[key] = d[idx]

      # M-13 协议层固定单位：lb_drel/rb_drel 一律为米制浮点。
      # fields 循环在 idx==0 时可能写入原始雷达值（单位不确定），此处无条件覆盖；
      # 无主雷达数据时删除该键，让车机解析器回退到 -999999 无目标哨兵。
      # main_*_drel 单位为 mm、后向距离常以负值表示，取绝对值后换算为米。
      for side in ("lb", "rb"):
        key = f"{side}_drel"
        main = snap[f"main_{side}_drel"]
        if main is not None:
          msg[key] = round(abs(main) / 1000.0, 1)
        else:
          msg.pop(key, None)

      #雷达或摄像头是否存在标志
      msg['lidar_l'] = snap["lidar_l"]
      msg['lidar_r'] = snap["lidar_r"]
      msg['camera_l'] = snap["camera_l"]
      msg['camera_r'] = snap["camera_r"]

      #来自共享数据
      if snap["roadcate"] is not None:
        msg['roadcate'] = snap["roadcate"]
      if snap["lat_a"] is not None:
        msg['lat_a'] = round2(snap["lat_a"])
      if snap["max_curve"] is not None:
        msg['max_curve'] = round2(snap["max_curve"])

      # carrotMan数据
      if self.sm.alive['carrotMan']:
        carrotMan = self.sm['carrotMan']
        msg["desire_speed"] = int(carrotMan.desiredSpeed)  # 期望速度
        atc_type = carrotMan.atcType
        road_name = carrotMan.szPosRoadName
        x_spd_type = carrotMan.xSpdType
        x_spd_dist = carrotMan.xSpdDist
        op_blocked = ("none" not in atc_type and "prepare" not in atc_type)
        road_blocked = ("隧道" in road_name) or (x_spd_type >= 0 and 0 < x_spd_dist < 500)
        with self._lock:
          self.shared_data.op_blocked = op_blocked
          self.shared_data.road_blocked = road_blocked
        snap["op_blocked"] = op_blocked
        snap["road_blocked"] = road_blocked

        # BUG-2：从稳定的 carrotMan.atcType 字符串派生 atc_state，消除对 modelV2.alive
        # 的依赖（modelV2 偶发不 alive 时变道完成确认不再丢失/退化为超时）。
        # 下方 modelV2 路径若 alive 仍会用更精准的 meta.laneChangeState.raw 覆盖。
        if "laneChangeFinishing" in atc_type:
          msg["atc_state"] = 3
        elif "laneChangeStarting" in atc_type:
          msg["atc_state"] = 2
        elif "preLaneChange" in atc_type:
          msg["atc_state"] = 1
        else:
          msg["atc_state"] = 0

      msg['blind_enable'] = (snap["lidar_l"] or snap["camera_l"]) and (snap["lidar_r"] or snap["camera_r"])
      msg['op_blocked'] = snap["op_blocked"]
      msg['road_blocked'] = snap["road_blocked"]

    # 来自模型的消息
    if self.sm.alive['modelV2']:
      modelV2 = self.sm['modelV2']
      meta = modelV2.meta
      #添加事件
      if hasattr(meta, 'eventType'):
        model_event_type = meta.eventType
        if model_event_type > 0 and model_event_type != self.model_event_type:
          self.model_event_type = model_event_type
          event_type_val = model_event_type & 255
          event_type_id = int((model_event_type - event_type_val) / 256)
          msg['sound'] = event_type_val
          cloudlog.info(f"------sound index {event_type_val}")
      #倒计时
      if hasattr(meta, 'leftSec'):
        sec_count_down = meta.leftSec
        if self.sec_count_down != sec_count_down:
          self.sec_count_down = sec_count_down
          if sec_count_down == 0: #AudibleAlert.longDisengaged
            msg['sound'] = 26
            cloudlog.info(f"------sound index {msg['sound']}")
          elif 0 < sec_count_down <= 10: #audio_x
            msg['sound'] = 30 + sec_count_down
            cloudlog.info(f"------sound index {msg['sound']}")
          elif sec_count_down == 11: #promptDistracted
            msg['sound'] = 23
            cloudlog.info(f"------sound index {msg['sound']}")
      #转向灯状态
      if hasattr(meta, 'blinker'):
        msg['blinker'] = meta.blinker
      if isOnroad:
        left_edge_prob = max(1 - modelV2.roadEdgeStds[0], 0)
        right_edge_prob = max(1 - modelV2.roadEdgeStds[1], 0)
        msg['prob'] = True
        msg['l_lane_prob'] = round(modelV2.laneLineProbs[0], 1)
        msg['l_line_prob'] = round(modelV2.laneLineProbs[1], 1)
        msg['r_line_prob'] = round(modelV2.laneLineProbs[2], 1)
        msg['r_lane_prob'] = round(modelV2.laneLineProbs[3], 1)
        msg['l_edge_prob'] = round(left_edge_prob, 1)
        msg['r_edge_prob'] = round(right_edge_prob, 1)

        msg['l_lane_width'] = round(meta.laneWidthLeft, 1)
        msg['r_lane_width'] = round(meta.laneWidthRight, 1)
        msg['l_edge_dist'] = round(meta.distanceToRoadEdgeLeft, 1)
        msg['r_edge_dist'] = round(meta.distanceToRoadEdgeRight, 1)
        msg['atc_state'] = meta.laneChangeState.raw
        if hasattr(meta, 'laneWidth'):
          msg['lane_width'] = round(meta.laneWidth, 1)

        if snap["max_curve"] is None and hasattr(modelV2, 'orientationRate') and len(modelV2.orientationRate.z) > 0:
          orientation_rate_z = self._capnp_list_to_list(modelV2.orientationRate.z)
          if orientation_rate_z:
            # 找到最大方向变化率（表示最大曲率点）
            max_index = max(range(len(orientation_rate_z)), key=lambda i: abs(orientation_rate_z[i]))
            max_orientation_rate = orientation_rate_z[max_index]
            msg['max_curve'] = round1(max_orientation_rate)

        # 如果字段存在才赋值
        if snap["leftFrontBlind"] is None and hasattr(meta, 'leftFrontBlind'):
          msg['l_front_blind'] = meta.leftFrontBlind
        if snap["rightFrontBlind"] is None and hasattr(meta, 'rightFrontBlind'):
          msg['r_front_blind'] = meta.rightFrontBlind

    self._apply_cruise_state(msg, snap)

    return json.dumps(msg)

  def _build_base_fields(self, snap=None):
    """Q-2: 三个 make_*_message 公共基础字段（逐字一致部分）。

    各函数保留各自差异部分（navi 多 vEgo/aEgo/steer/driver_steering/盲区，
    blinker 多 gas_press/break_press），不在此处合并。
    Q-1: 接受读快照 snap（可选），使 _apply_cruise_state 走同一快照；
    snap 为 None 时（make_broadcast_message 等无锁调用方）直接读 shared_data。
    """
    msg = {}
    msg['ip'] = self.local_ip_address
    msg['port'] = self.listen_port
    msg['device'] = "op"
    isOnroad = self.params.get_bool("IsOnroad")
    msg['IsOnroad'] = isOnroad
    if isOnroad:
      sd = (lambda f: snap[f]) if snap is not None else (lambda f: getattr(self.shared_data, f))
      if sd("carState"):
        if sd("v_cruise_kph") is not None:
          msg['v_cruise_kph'] = sd("v_cruise_kph")  # 巡航速度
        if sd("v_ego_kph") is not None:
          msg['v_ego_kph'] = sd("v_ego_kph")  # 当前速度
    return msg, isOnroad, snap

  def _apply_cruise_state(self, msg, snap=None):
    """Q-2: 三处逐字重复的巡航状态推导（selfdriveState/cruise_valid/engaged）。
    Q-1: 读 shared_data 走快照（navi/blinker 传 snap）或直读（make_lidar_message 无 snap）。
    """
    sd = (lambda f: snap[f]) if snap is not None else (lambda f: getattr(self.shared_data, f))
    #===============巡航状态处理==============
    if self.sm.alive['selfdriveState']:
      selfdrive = self.sm['selfdriveState']
      self.shared_data.selfdrive_active = True if selfdrive.active else False
      if snap is not None:
        # Q-1: 保持读路径快照语义——selfdrive_active 在 _apply_cruise_state 入口
        # 由 sm 状态推导后回写快照（该字段语义上归 sm 所有，快照入口冻结的
        # 是上一帧 carState 值，此处取当前帧推导值才等价重构前行为）。
        snap['selfdrive_active'] = self.shared_data.selfdrive_active
    # 巡航系统是否已激活
    if sd("cruise_valid") is not None:
      msg['active'] = sd("cruise_valid")
    # 是否在巡航
    cruise_enable = False
    if sd("selfdrive_active") is not None and sd("selfdrive_active"):
      cruise_enable = True
    # 在巡航，active强制为True
    if cruise_enable:
      msg['active'] = True
    # 若engaged不存在则赋值巡航状态
    if not msg.get('engaged', False):
      msg['engaged'] = cruise_enable

  def make_lidar_message(self):
    snap = self._shared_snapshot()
    msg, isOnroad, _ = self._build_base_fields(snap)

    if isOnroad:
      self._apply_cruise_state(msg, snap)

      if self.sm.alive['carrotMan']:
        carrotMan = self.sm['carrotMan']
        msg['atc_type'] = carrotMan.atcType
        msg['road_name'] = carrotMan.szPosRoadName

    return json.dumps(msg)

  def make_blinker_message(self):
    snap = self._shared_snapshot()
    msg, isOnroad, _ = self._build_base_fields(snap)

    if isOnroad:
      # 车辆状态（blinker 版多带 gas_press/break_press，保留在此处）
      if snap["carState"]:
        if snap["gas_press"] is not None:
          msg["gas_press"] = snap["gas_press"]
        if snap["break_press"] is not None:
          msg["brake_press"] = snap["break_press"]  # 对齐车机 CarrotTelemetryParser 的 brake_press
      # 雷达数据
      if self.sm.alive['radarState']:  # and self.sm.updated['radarState']:
        radar_state = self.sm['radarState']
        # 当前车道前车（Q-3: leadOne 经 parse_lead 适配，hasattr 收敛到适配层）
        lead = parse_lead(getattr(radar_state, 'leadOne', None))
        if lead.status:
          msg["lead1"] = True
          if lead.d_rel is not None:
            msg["drel"] = round1(lead.d_rel)
          if lead.v_lead is not None:
            msg["vlead"] = round1(lead.v_lead * 3.6)
          if lead.v_rel is not None:
            msg["vrel"] = round1(lead.v_rel * 3.6)
          if lead.a_rel is not None:
            msg["lead_accel"] = lead.a_rel
        else:
          msg["lead1"] = False

    # 来自模型的消息
    if self.sm.alive['modelV2']:
      meta = self.sm['modelV2'].meta
      if hasattr(meta, 'blinker'):
        if snap["blinker_ctrl"] == BLINKER_NONE or meta.blinker != "none":
          msg['blinker'] = meta.blinker
        elif snap["blinker_ctrl"] == BLINKER_LEFT:
          if self.stockBlinkerCtrl == 0:
            msg['blinker'] = "left"
          else:
            msg['blinker'] = "stockleft"
        elif snap["blinker_ctrl"] == BLINKER_RIGHT:
          if self.stockBlinkerCtrl == 0:
            msg['blinker'] = "right"
          else:
            msg['blinker'] = "stockright"

    self._apply_cruise_state(msg, snap)

    return json.dumps(msg)

  def make_broadcast_message(self, port, device):
    msg = {}
    msg['ip'] = self.local_ip_address
    msg['port'] = port
    msg['device'] = device

    return json.dumps(msg)

  def navi_get_broadcast_address(self):
    # 修改为支持PC的多接口检测
    if PC:
        interfaces = ['wlan0', 'eth0', 'enp0s3', 'br0']  # 常见PC接口
        for iface in interfaces:
            try:
                with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                    ip = fcntl.ioctl(
                        s.fileno(),
                        0x8919,  # SIOCGIFBRDADDR
                        struct.pack('256s', iface.encode('utf-8')[:15])
                    )[20:24]
                    return socket.inet_ntoa(ip)
            except Exception:
                continue
        return "255.255.255.255"  # 回退地址
    else:
      iface = b'wlan0'
    try:
      with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        ip = fcntl.ioctl(
          s.fileno(),
          0x8919,
          struct.pack('256s', iface)
        )[20:24]
        return socket.inet_ntoa(ip)
    except (OSError, Exception):
      return None

  def navi_get_local_ip(self):
      try:
          # 외부 서버와의 연결을 통해 로컬 IP 확인
          with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
              s.connect(("8.8.8.8", 80))  # Google DNS로 연결 시도
              return s.getsockname()[0]
      except Exception as e:
          return f"Error: {e}"

def main():
  amap_navi = AmapNaviServ()

if __name__ == "__main__":
  main()
