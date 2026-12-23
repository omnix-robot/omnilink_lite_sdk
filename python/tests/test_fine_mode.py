import math
from dataclasses import replace

import pytest
from omnilink import FineMode, protocol
from fake_device import angle_payload
from test_motion import device, position


def tick(s,t,x,key,other=0):
    return s.update_degrees([x,other,0,0,0,0,0],pressed=key,stamp=t)


def test_smooth_enter_release_and_freeze():
    s=FineMode("left",reach_ratio=1.296997108)
    tick(s,0,0,False)
    tick(s,.05,0,True)
    assert s.gain==pytest.approx((1+s.fine_gain)/2)
    v=tick(s,.1,1,True)
    assert v[0]==pytest.approx(.257003914)
    for n in range(1,121):
        assert tick(s,.1+n*.005,1,False)==v
    assert s.gain==1.
    assert tick(s,.71,1.2,False)[0]==pytest.approx(v[0]+.3)
    assert tick(s,.72,1.,False)[0]==pytest.approx(v[0]+.2)
    assert tick(s,.73,3.,False)[0]==pytest.approx(3.)
    assert tick(s,.74,4.,False)[0]==pytest.approx(4.)


def test_cap_limits_repress_and_independent_axes():
    s=FineMode("right")
    for n in range(600):
        q=tick(s,n*.005,min(n*.2,70),n<500)
        assert 0<=q[0]<=70 and s.gap_m<=.05
    assert math.radians(70-q[0])*.625<=.050000001
    assert tick(s,3.,70,False,4)[0]==q[0]
    assert tick(s,3.005,70,True,4)[0]==q[0]
    assert -100 <= tick(s,3.01,250,True,-100)[1] < -35
    assert all(l<=x<=h for l,x,h in zip(s.low,s.virtual,s.high))
    with pytest.raises(ConnectionError):
        tick(s,4.,0,False)


@pytest.mark.parametrize("side,low,high", [("left", -40, 215), ("right", -215, 40)])
def test_j2_travel(side, low, high):
    mode = FineMode(side)
    assert (mode.low[1], mode.high[1]) == pytest.approx((math.radians(low), math.radians(high)))
    for i, angle in enumerate([low-1, low, -180.01, -180, -179.99, -90, 0, 90, 179.99, 180, 180.01, high, high+1]):
        actual = tick(mode, i*.01, 0, False, angle)
        assert actual[1] == pytest.approx(max(low, min(angle, high)))


def test_api_pair_clock_wrap_clutch_and_restart(device,position):
    device.enable_fine_mode(target=1/3)  # Explicit local override remains supported.
    position(0,0,clock=0xffff0000)
    device.read_scaled_arms()
    device.set_fine_pressed(True)
    position(100000,300,-300,clock=0xffff0000+100000)
    q=device.read_scaled_arms()
    assert q["right"][0]==pytest.approx(1)
    assert q["left"][0]==pytest.approx(-1)
    device.set_fine_pressed(False)
    for us in (200000,300000):
        position(us,300,-300,clock=0xffff0000+us)
        assert device.read_scaled_arms()==q
    position(310000,600,-600,flags=128,clock=0xffff0000+310000)
    assert device.read_scaled_arms()==q
    position(320000,750,-750,flags=8,clock=0xffff0000+320000)
    assert device.read_scaled_arms()==q
    position(330000,850,-850,flags=8,clock=0xffff0000+330000)
    assert device.read_scaled_joints()[0]==pytest.approx(2.5)
    assert device.align_to_real()[0]==pytest.approx(8.5)


def test_momentary_mode_tracks_device_rate_without_resetting_both_arms(device,position):
    from test_motion import publish
    device.enable_fine_mode()
    position(0,0)
    device.read_scaled_arms()
    device.set_fine_pressed(True)
    position(100000,300,-300)
    q=device.read_scaled_arms()
    assert [q[s][0] for s in ("right","left")]==pytest.approx([.9,-.9])
    for tick, value, expected in [(110000,300,.9),(120000,400,1.9)]:
        sample = position(tick,value,-value)
        publish(device, dict(sample, fine=100, revision=2))
        q=device.read_scaled_arms()
        assert [q[s][0] for s in ("right","left")]==pytest.approx([expected,-expected])


def test_wire_flag_does_not_change_angles():
    def parse(flag):
        return protocol.parse_angle(angle_payload("right",1,[-17000,0,0,0,0,0,0],extended_mask=flag))
    before,after=parse(1),parse(129)
    assert after.fine_held and not before.fine_held
    assert replace(after,fine_held=False)==before


def test_clutch_reanchors_without_repayment_or_extra_motion():
    s = FineMode("left")
    def move(t,x,held=False,release=0):
        return s.update_degrees([x]+[0]*6,pressed=False,stamp=t,clutch=held,clutch_release=release)[0]

    with pytest.raises(ConnectionError):
        move(0,60,True)
    start = move(0,60)
    assert move(.01,20,True)==start
    assert move(.01,20)==start
    assert move(.02,30)==pytest.approx(70)
    assert move(.03,-40,True)==pytest.approx(70)
    assert move(.04,-50)==pytest.approx(70)
    assert move(.05,-52)==pytest.approx(68)
    # A press and release between reads must not leak the hidden movement.
    assert move(.06,10,release=1)==pytest.approx(68)
    assert move(.07,15,release=1)==pytest.approx(73)
    assert move(.08,15,True,1)==pytest.approx(73)
    assert move(.09,15,release=2)==pytest.approx(73)
    assert move(.10,17,release=2)==pytest.approx(75)
    s.reset()
    assert not s.has_clutch_offset
    assert move(.11,17)==pytest.approx(17)


def test_clutch_preserves_only_fine_gap_for_recovery():
    s = FineMode("right")
    tick(s,0,0,False)
    assert tick(s,.1,3,True)[0]==pytest.approx(1)
    gap = s.gap_m
    for t,x,held in ((.15,30,True),(.25,50,True),(.30,50,False)):
        v = s.update_degrees([x]+[0]*6,pressed=t<.2,stamp=t,clutch=held)
        assert v[0]==pytest.approx(1) and s.gap_m==gap
    assert tick(s,.45,50,False)[0]==pytest.approx(1)
    assert tick(s,.46,51,False)[0]==pytest.approx(2.5)
    assert tick(s,.47,54,False)[0]==pytest.approx(7)
    assert tick(s,.48,55,False)[0]==pytest.approx(8)
    assert s.gap_m==0


def test_client_local_and_physical_clutch(device,position):
    device.enable_fine_mode()
    position(0,6000,-6000)
    q = device.read_scaled_arms()
    device.set_clutch_pressed(True)
    position(10000,3000,-3000)
    assert device.read_scaled_arms()==q
    position(20000,2000,-2000,flags=128)
    device.set_clutch_pressed(False)
    assert device.read_scaled_arms()==q
    position(30000,1500,-1500,flags=8)
    assert device.read_scaled_arms()==q
    position(40000,2500,-2500,flags=8)
    q = device.read_scaled_arms()
    assert q["right"][0]==pytest.approx(70) and q["left"][0]==pytest.approx(-70)
    device.set_clutch_pressed(True)
    device.set_clutch_pressed(False)
    position(50000,400,-400,flags=8)
    assert device.read_scaled_arms()==q
    assert device.align_arms_to_real()["left"][0]==pytest.approx(-4)
