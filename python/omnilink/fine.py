"""Momentary precision scaling in Lite joint space. No solver dependency."""
from math import acos, copysign, degrees, dist, isfinite, radians
from .protocol import AXES, SIDES


# Standard DH zero and mechanical stops in omnilink_lite.urdf, except left J2,
# which is measured on the device. The bundled legacy model uses continuous
# joints, so it cannot supply these stops.
_LIMITS = {
    "left": ((-158, -40, -158, -125, -159.260299005, -105, -125),
             (158, 215, 158, 125, 156.739700995, 105, 125)),
    "right": ((-158, -215, -158, -125, -158, -105, -125),
              (158, 40, 158, 125, 158, 105, 125)),
}
# Upper bounds in metres, each joint to index trigger. Sum downstream
# URDF translation lengths, rounded up. This also bounds motion near singularities.
_RADII = (.625, .570, .424, .370, .193, .139, .100)


class FineMode:
    """One instance per arm and reader. Use raw, continuous J1–J7 radians.

    reach_ratio is follower reach / master reach. Each call takes the newest
    sample and a monotonic timestamp in seconds. Re-anchor after a disconnect.
    """
    def __init__(self, side, *, reach_ratio=1., target=1/3, enter=.1, leave=.2,
                 recovery=.5, cap_m=.05, limits=None, tcp_urdf=None, cap_deg=15.):
        if side not in SIDES:
            raise ValueError("Expected left or right")
        if (not all(isfinite(x) and x>0 for x in (reach_ratio,target,enter,leave,recovery,cap_m))
                or recovery>1 or target>1):
            raise ValueError("Invalid precision settings")
        if limits is None:
            limits = [tuple(map(radians, v)) for v in _LIMITS[side]]
        self.low,self.high = (tuple(map(float, v)) for v in limits)
        if (len(self.low)!=AXES or len(self.high)!=AXES or
                not all(isfinite(l) and isfinite(h) and l<h for l,h in zip(self.low,self.high))):
            raise ValueError("Expected seven joint limits in radians")
        self.reach_ratio = reach_ratio
        self._fk = None
        if tcp_urdf is not None:
            from .kinematics import forward_kinematics
            def pose(q):
                return forward_kinematics(side, map(degrees,q), urdf=tcp_urdf, tip=side+"_trigger_tcp")
            pose((0.,)*7)  # Resolve and cache the fixed TCP before taking any samples.
            self._fk = pose
        self.configure(target=target, cap_m=cap_m, cap_deg=cap_deg)
        self.enter,self.leave,self.recovery,self.cap_m = enter,leave,recovery,cap_m
        self.reset()

    def reset(self):
        self.measured = self.virtual = self.stamp = None
        self.clutch_held = self.rebased = False
        self._release = self._origin = self._reference = None
        self.progress = self.gap_m = self.gap_rad = 0.
        self.gain = 1.

    @property
    def has_clutch_offset(self):
        return self._origin is not None

    def configure(self, *, target, cap_m, cap_deg):
        """Change settings on the sampling thread without moving the virtual arm."""
        if not (isfinite(cap_m) and cap_m > 0 and 0 < cap_deg <= 180):
            raise ValueError("Invalid precision settings")
        self.set_target(target)
        self.cap_m, self.cap_rad = cap_m, radians(cap_deg)

    def set_target(self, target):
        """Update the gain for future increments without changing the current pose."""
        if not 0 < target <= 1:
            raise ValueError("Invalid precision rate")
        self.fine_gain = min(1.,target/self.reach_ratio)

    def _limit_pose(self, raw, candidate, err, gain):
        actual = self._fk(raw)
        # Lowering a limit cannot suddenly move an already offset arm.
        cap = max(self.cap_m,self.gap_m)
        turn = max(self.cap_rad,self.gap_rad)
        before = max(self.gap_m/cap,self.gap_rad/turn)

        def check(q):
            pose = self._fk(q)
            dot = sum(x*y for x,y in zip(actual["orientation_xyzw"],pose["orientation_xyzw"]))
            distance = dist(actual["position_m"],pose["position_m"])
            angle = 2*acos(min(1.,abs(dot)))
            return max(distance/cap, angle/turn), distance, angle

        result = check(candidate)
        if result[0] > 1 or (before > .85 and result[0] > before and gain < 1):
            base = tuple(max(l,min(h,x-e)) for x,e,l,h in zip(raw,err,self.low,self.high))
            def mix(t):
                return tuple(a+t*(b-a) for a,b in zip(base,candidate))
            weight = min(1.,(1-before)/.15) if result[0] > before else 1.
            q = mix(weight)
            result = check(q)
            if result[0] > 1:
                # A change in leverage can make even a 1:1 increment infeasible.
                low,high = 0.,weight
                result = check(base)
                if result[0] > 1:
                    base,high,result = raw,1.,(0.,0.,0.)
                q = base
                for _ in range(14):
                    t = (low+high)*.5
                    trial = mix(t)
                    metrics = check(trial)
                    if metrics[0] <= 1:
                        low,q,result = t,trial,metrics
                    else:
                        high = t
            candidate = q
        self.gap_m,self.gap_rad = result[1:]
        return tuple(candidate)

    def update(self, measured, *, pressed, stamp, clutch=False, clutch_release=0):
        """Hold the virtual arm while clutched. Rebase on the first free sample.

        clutch_release changes on release, including when a whole press was
        missed between reads. The saved origin is independent of fine recovery.
        """
        q = tuple(map(float,measured))
        if (len(q)!=AXES or not all(map(isfinite,q)) or not isfinite(stamp)
                or type(pressed) is not bool or type(clutch) is not bool):
            raise ValueError("Expected seven finite joint angles, timestamp and boolean key")
        if self.stamp is None:
            if clutch:
                raise ConnectionError("请先释放离合，再建立主臂参考")
            self._release = clutch_release
            raw = tuple(max(l,min(h,x)) for x,l,h in zip(q,self.low,self.high))
            self.stamp,self.measured,self.virtual = stamp,raw,raw
            return raw
        dt = stamp-self.stamp
        if dt < 0 or dt > .2+1e-9:
            raise ConnectionError("精细模式采样中断，请停止并重新对齐")
        self.rebased = not clutch and (self.clutch_held or clutch_release != self._release)
        self.clutch_held,self._release = clutch,clutch_release
        self.stamp = stamp
        p = min(1.,self.progress+dt/self.enter) if pressed else max(0.,self.progress-dt/self.leave)
        self.progress = p
        blend = p*p*(3-2*p)
        gain = 1-(1-self.fine_gain)*blend
        catch = 0. if pressed else self.recovery*(1-blend)
        old,virtual = self.measured,self.virtual
        self.gain = gain
        if clutch:
            return virtual
        if self.rebased:
            # Keep the pre-clutch reference, including any outstanding fine gap.
            self._origin,self._reference = q,old
            return virtual
        if dt==0:
            return virtual
        if self._origin is not None:
            q = (ref+(x-origin) for ref,x,origin in zip(self._reference,q,self._origin))
        raw = tuple(max(l,min(h,x)) for x,l,h in zip(q,self.low,self.high))
        self.measured = raw
        if raw==old:
            return virtual
        if old==virtual and gain==1:
            self.gap_m = self.gap_rad = 0.
            self.virtual = raw
            return raw

        d = tuple(x-y for x,y in zip(raw,old))
        err = tuple(x-y for x,y in zip(old,virtual))
        # Relax attenuation only for moves that grow the weighted offset.
        if not self._fk and self.gap_m>.85*self.cap_m and sum(w*copysign(1,e)*a if e else w*abs(a)
                for w,e,a in zip(_RADII,err,d))>0:
            gain += (1-gain)*min(1.,(self.gap_m/self.cap_m-.85)/.15)
        self.gain = gain
        nxt = []
        for i,(x,e,a) in enumerate(zip(raw,err,d)):
            if a==0:
                nxt.append(virtual[i])
                continue
            # Move with the hand. A stationary axis never repays another axis' offset.
            residual = e+(1-gain)*a
            if catch and e:
                residual -= copysign(catch*abs(a),e)
                if residual*e<=0:
                    residual = 0.
            nxt.append(max(self.low[i],min(self.high[i],x-residual)))
        if self._fk:
            self.virtual = self._limit_pose(raw,nxt,err,gain)
            return self.virtual
        bound = sum(w*abs(x-v) for w,x,v in zip(_RADII,raw,nxt))
        if bound>self.cap_m:
            # Blend back toward the unit-gain increment, never toward a timed pose.
            # Convexity guarantees the bound even on a single large sample.
            f = max(0.,(self.cap_m-self.gap_m)/(bound-self.gap_m))
            for i,a in enumerate(d):
                if a:
                    base = max(self.low[i],min(self.high[i],raw[i]-err[i]))
                    nxt[i] = base+f*(nxt[i]-base)
            bound = sum(w*abs(x-v) for w,x,v in zip(_RADII,raw,nxt))
        self.gap_m = min(self.cap_m,bound)
        self.virtual = tuple(nxt)
        return self.virtual

    def update_degrees(self, measured, *, pressed, stamp, clutch=False, clutch_release=0):
        return [degrees(q) for q in self.update(map(radians,measured),pressed=pressed,stamp=stamp,
                                                clutch=clutch,clutch_release=clutch_release)]
