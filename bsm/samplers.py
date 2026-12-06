"""后台定位线程的可选视觉采样控制器（小地图特殊奇波、抓捕结算、星结与骑乘状态）。"""
import logging

_UNAVAILABLE_CAPTURE_STATES = frozenset(("未找到游戏", "抓屏失败", "已选窗口已关闭", "目标窗口不可见"))
_LOST_WINDOW_CAPTURE_STATES = frozenset(("未找到游戏", "已选窗口已关闭", "目标窗口不可见"))
_IGNORED_CATCH_REJECTS = frozenset(("", "no_bottom_panel", "empty_frame", "ocr_unavailable"))


def _is_cloud_capture(capture):
    return (
        getattr(capture, "cloud", False) is True
        and isinstance(getattr(capture, "viewport", None), tuple)
    )


class MinimapKiboSampler:
    """小地图特殊奇波标记 4 Hz 采样控制器。"""

    def __init__(self):
        self.next_check = 0.0
        self.tracking_active = False
        self.last_hit = -1e9

    def step(self, worker, hooks, *, located, fix, frame, now):
        if located:
            if now >= self.next_check:
                self.next_check = now + 0.25
                kibo_hits = worker.sample_optional(
                    "小地图特殊奇波", hooks["detect_minimap_special_kibo"], frame
                )
                if kibo_hits:
                    self.tracking_active = True
                    self.last_hit = now
                    worker.events.put(("minimap_kibo", (fix, tuple(kibo_hits), now)))
                elif self.tracking_active:
                    worker.events.put(("minimap_kibo", (fix, (), now)))
                    if now - self.last_hit > 2.5:
                        self.tracking_active = False
        elif self.tracking_active:
            self.tracking_active = False
            worker.events.put(("minimap_kibo_clear", None))


class CatchScreenSampler:
    """奇波抓捕结算界面自适应采样控制器（底部白板预检 -> 整屏抓取 -> 软暂停/真关闭）。"""

    def __init__(self):
        self.next_check = 0.0
        self.screen_active = False
        self.session_open = False
        self.absent_frames = 0
        self.fast_until = 0.0
        self.prev_thumb = None
        self.last_reject = ("", -1e9)
        self.last_ocr_notice = None

    def _clear(self, worker):
        self.prev_thumb = None
        self.fast_until = 0.0
        self.absent_frames = 0
        if self.screen_active or self.session_open:
            self.screen_active = False
            self.session_open = False
            worker.events.put(("catch_clear", None))

    def _probe(self, hooks, capture):
        np = hooks["np"]
        should_grab_full = True
        if hasattr(capture, "grab_catch_panel"):
            panel = capture.grab_catch_panel()
            if isinstance(panel, np.ndarray):
                should_grab_full = hooks["is_bottom_white_panel"](panel)
            elif isinstance(capture, hooks["Capture"]):
                should_grab_full = False
        if not should_grab_full:
            return None, None, False, None
        full_frame = capture.grab_client()
        if full_frame is None:
            return None, None, False, None
        thumb, fdiff, sharp = hooks["compute_frame_quality"](full_frame, self.prev_thumb)
        analyze = hooks["analyze_catch_frame"]
        try:
            res = analyze(full_frame, frame_diff=fdiff, sharpness=sharp)
        except TypeError:
            res = analyze(full_frame)
        return res, full_frame, True, thumb

    def step(self, worker, hooks, capture, *, minimap_vis, located, star_bond_active, capture_state, now):
        if not (worker.sweep_active.is_set() and worker.catch_active.is_set()):
            if self.screen_active or self.session_open or self.prev_thumb is not None:
                self._clear(worker)
            return

        if (not minimap_vis
                and not located
                and not star_bond_active
                and capture_state not in _UNAVAILABLE_CAPTURE_STATES
                and now >= self.next_check):
            in_fast_window = self.screen_active or now < self.fast_until
            self.next_check = now + (0.15 if in_fast_window else 0.25)

            checked = worker.sample_optional("抓捕识别", self._probe, hooks, capture)
            ocr_notice = hooks["default_ocr_notice"]()
            if ocr_notice != self.last_ocr_notice:
                self.last_ocr_notice = ocr_notice
                worker.events.put(("ocr_capability", ocr_notice))
            if checked is not None:
                catch_result, full_frame, panel_hit, new_thumb = checked
            else:
                catch_result, full_frame, panel_hit, new_thumb = (None, None, False, None)
            if panel_hit:
                self.prev_thumb = new_thumb
                self.fast_until = now + 1.5
                self.next_check = now + 0.15
            else:
                self.prev_thumb = None
            if catch_result is not None and catch_result.is_catch_screen:
                self.absent_frames = 0
                self.screen_active = True
                self.session_open = True
                shot = full_frame.copy() if catch_result.is_special else None
                worker.events.put(("catch_frame", (catch_result, shot)))
            else:
                reason = getattr(catch_result, "reject_reason", "") if catch_result is not None else ""
                if reason not in _IGNORED_CATCH_REJECTS:
                    if reason != self.last_reject[0] or now - self.last_reject[1] >= 10.0:
                        logging.info("自动截图拦截非结算界面: reason=%s", reason)
                        self.last_reject = (reason, now)
                if self.screen_active:
                    # 小地图仍未恢复期间（切窗失焦/点查看详情/单帧 OCR 漏检）：连续 2 帧缺失才发软暂停，
                    # 仅保底提交未落盘缓冲帧而不清空会话锁，彻底防止返回同一结算页后重复截第二张。
                    self.absent_frames += 1
                    if self.absent_frames >= 2:
                        self.screen_active = False
                        self.absent_frames = 0
                        worker.events.put(("catch_pause", None))
        elif ((minimap_vis or located or star_bond_active
               or capture_state in _LOST_WINDOW_CAPTURE_STATES)
              and (self.screen_active or self.session_open or self.prev_thumb is not None)):
            self._clear(worker)


class StarBondSampler:
    """星结界面两级 ROI 采样控制器（右下角靶心键预检 -> 左侧星结卡二次确认）。"""

    def __init__(self, hooks):
        self.monitor = hooks["StarBondMonitor"]()
        self.next_check = 0.0
        self.active = False
        self.prev_minimap_visible = True

    def _probe(self, hooks, capture):
        np = hooks["np"]
        StarBondObservation = hooks["StarBondObservation"]
        obs = None
        if _is_cloud_capture(capture) and hasattr(capture, "grab_cloud_view"):
            view = capture.grab_cloud_view()
            if isinstance(view, np.ndarray):
                obs = hooks["inspect_star_bond_state"](
                    view, minimap_visible=False,
                    preferred_layout=self.monitor.preferred_layout,
                )
        if obs is None and hasattr(capture, "grab_star_bond_br_roi"):
            br_res = capture.grab_star_bond_br_roi()
            if (isinstance(br_res, tuple) and len(br_res) == 2
                    and isinstance(br_res[0], np.ndarray)):
                br_frame, client_size = br_res
                btn_hit, btn_strong, lay, btn_m = hooks["inspect_star_bond_button"](
                    br_frame, client_size,
                    preferred_layout=self.monitor.preferred_layout,
                )
                if not btn_hit:
                    obs = StarBondObservation(
                        active=False, button_hit=False, cards_hit=False,
                        reason="no_button", layout=lay, metrics=btn_m,
                    )
                else:
                    left_res = (capture.grab_star_bond_left_roi()
                                if hasattr(capture, "grab_star_bond_left_roi") else None)
                    if (isinstance(left_res, tuple) and len(left_res) == 3
                            and isinstance(left_res[0], np.ndarray)):
                        left_frame, l_size, l_origin = left_res
                        card_n, has_glow, card_lay, card_m = hooks["inspect_star_bond_cards"](
                            left_frame, l_size, roi_origin=l_origin, preferred_layout=lay,
                        )
                        cards_hit = bool(
                            card_n >= 2 or (card_n == 1 and has_glow and btn_strong)
                        )
                        obs = StarBondObservation(
                            active=cards_hit, button_hit=True, cards_hit=cards_hit,
                            reason=("star_bond_full" if card_n >= 2
                                    else "star_bond_single_card" if cards_hit
                                    else "no_cards"),
                            layout=card_lay, metrics={**btn_m, **card_m},
                        )
        if obs is None:
            return None
        return self.monitor.update(obs, minimap_visible=False)

    def step(self, worker, hooks, capture, *, minimap_vis, catch_screen_active, capture_state, now):
        eligible = (
            worker.sweep_active.is_set()
            and not catch_screen_active
            and capture_state not in _UNAVAILABLE_CAPTURE_STATES
        )
        if eligible:
            if minimap_vis:
                if self.active or self.monitor.active:
                    self.monitor.update(
                        hooks["StarBondObservation"](active=False, reason="minimap_visible"),
                        minimap_visible=True,
                    )
                    if self.active:
                        logging.info("星结状态变化: True -> False (reason=minimap_visible)")
                        self.active = False
                        worker.events.put(("star_bond_state", False))
            elif self.prev_minimap_visible or now >= self.next_check:
                self.next_check = now + 0.18
                sb_active = worker.sample_optional("星结识别", self._probe, hooks, capture, now=now)
                if sb_active is not None and sb_active != self.active:
                    obs = self.monitor.last_observation
                    m = obs.metrics
                    logging.info(
                        "星结状态变化: %s -> %s (reason=%s, layout=%s, btn=%s, cards=%s, "
                        "paired=%s, conf=%s, r1=%s, r2=%s)",
                        self.active, sb_active, obs.reason, obs.layout,
                        obs.button_hit, obs.cards_hit, m.get("paired_n", "-"),
                        m.get("confidence", "-"), m.get("r1", "-"), m.get("r2", "-"),
                    )
                    self.active = sb_active
                    worker.events.put(("star_bond_state", sb_active))
        elif self.active or self.monitor.active:
            if self.active:
                logging.info("星结状态重置: True -> False")
            self.monitor.reset()
            self.active = False
            worker.events.put(("star_bond_state", False))
        self.prev_minimap_visible = minimap_vis


class MountSampler:
    """骑乘状态 4 Hz 采样控制器（支持云玩移动端界面、右下角技能栏 ROI 与手动下马残影抑制）。"""

    def __init__(self, hooks):
        self.monitor = hooks["MountMonitor"]()
        self.next_check = 0.0
        self.last_state = hooks["MountState"]()
        self.dismount_suppress_until = 0.0

    def notify_dismount(self, hooks, now, suppress_seconds):
        self.monitor.reset()
        self.last_state = hooks["MountState"]()
        self.dismount_suppress_until = now + suppress_seconds

    def _probe(self, hooks, capture, minimap_vis, now):
        obs = None
        if _is_cloud_capture(capture) and hasattr(capture, "grab_cloud_view"):
            view = capture.grab_cloud_view()
            if view is not None:
                obs = hooks["inspect_mobile_mount_state"](view)
                if obs.kind == "no_hud":
                    obs = hooks["inspect_mount_state"](
                        view, preferred_layout=self.monitor.preferred_layout
                    )
        if obs is None:
            roi_frame, client_size = capture.grab_mount_roi()
            if roi_frame is None:
                return None
            default_ocr_available = hooks["default_ocr_available"]
            use_ocr = default_ocr_available()
            obs = hooks["inspect_mount_state"](
                roi_frame,
                client_size,
                preferred_layout=self.monitor.preferred_layout,
                ocr_fn=hooks["default_ocr"] if use_ocr else None,
                ocr_available_fn=default_ocr_available if use_ocr else None,
                preferred_text_band=self.monitor.preferred_text_band,
                minimap_visible=minimap_vis,
            )
        if now < self.dismount_suppress_until:
            if obs.kind == "on_foot":
                self.dismount_suppress_until = 0.0
            elif obs.kind == "mounted":
                return hooks["MountState"](False, False)
        return self.monitor.update_observation(obs)

    def step(self, worker, hooks, capture, *, minimap_vis, catch_screen_active, star_bond_active, capture_state, now):
        MountState = hooks["MountState"]
        eligible = (
            worker.sweep_active.is_set()
            and not catch_screen_active
            and capture_state not in _UNAVAILABLE_CAPTURE_STATES
        )
        if eligible and not star_bond_active:
            if now >= self.next_check:
                self.next_check = now + 0.25
                mstate = worker.sample_optional(
                    "骑乘识别", self._probe, hooks, capture, minimap_vis, now, now=now
                )
                if mstate is not None and mstate != self.last_state:
                    if mstate.mounted != self.last_state.mounted:
                        obs = self.monitor.last_observation
                        m = obs.metrics
                        logging.info(
                            "骑乘状态变化: %s -> %s (kind=%s, reason=%s, layout=%s, "
                            "s2_v=%s, bg_v=%s, dc=%s, rx=%s, k2=%s, k3=%s, k4=%s, keycaps=%s, ocr=%s)",
                            self.last_state.mounted, mstate.mounted, obs.kind, obs.reason, obs.layout,
                            m.get("s2_v", "-"), m.get("bg_v", "-"), m.get("s2_dc", "-"),
                            m.get("s2_rx", "-"), m.get("k2", "-"), m.get("k3", "-"), m.get("k4", "-"),
                            m.get("keycaps", "-"),
                            f"b{m['ocr_band']}:{m.get('ocr_text', '')}" if "ocr_band" in m else "-",
                        )
                    self.last_state = mstate
                    worker.events.put(("mount_state", mstate))
        elif not eligible and self.last_state != MountState():
            if self.last_state.mounted:
                reason = (
                    "sweep_off" if not worker.sweep_active.is_set()
                    else "catch_screen" if catch_screen_active
                    else str(capture_state)
                )
                logging.info("骑乘状态重置: True -> False (reason=%s)", reason)
            self.monitor.reset()
            self.last_state = MountState()
            worker.events.put(("mount_state", self.last_state))
