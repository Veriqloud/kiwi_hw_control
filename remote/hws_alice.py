#!/bin/python

import socket, json, time, struct, sys, datetime, os, subprocess
#import numpy as np
import ctl_alice as ctl
from lib.fpga import get_tmp, save_tmp, update_tmp, Sync_Gc, wait_for_pps_ret, get_gc
import lib.gen_seq as gen_seq
from termcolor import colored
import numpy as np
from pathlib import Path
import builtins


# Prefix every log line with a timestamp. hws logs to ~/log/hws.log via
# systemd, but the messages had no time information, which made it impossible to
# correlate calibration steps (and failures like fs_a) with events on the other
# node. Shadowing the module-level `print` timestamps all existing calls without
# touching each one. Timestamps stay uncolored so the showlogs/logd ANSI parser
# renders the rest of the line as before.
def print(*args, **kwargs):
    ts = datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S.%f')[:-3]
    builtins.print(ts, *args, **kwargs)


####### convenient send and receive commands ########

def recv_exact(socket, l):
    m = bytes(0)
    while len(m)<l:
        chunk = socket.recv(l - len(m))
        if not chunk:                      # peer closed: raise instead of spinning
            raise ConnectionError("peer closed connection")
        m += chunk
    return m
    

# send command
def sendc(socket, command):
    print(colored(command, 'blue', force_color=True))
    b = command.encode()
    m = len(command).to_bytes(1, 'little')+b
    socket.sendall(m)

# receive command
def rcvc(socket):
    l = int.from_bytes(socket.recv(1), 'little')
    mr = recv_exact(socket, l)
    command = mr.decode().strip()
    print(colored(command, 'cyan', force_color=True))
    return command

# send integer
def send_i(socket, value):
    print(colored(value, 'blue', force_color=True))
    m = struct.pack('i', value)
    socket.sendall(m)

# receive integer
def rcv_i(socket):
    m = recv_exact(socket, 4)
    value = struct.unpack('i', m)[0]
    print(colored(value, 'cyan', force_color=True))
    return value

# receive long integer
def rcv_q(socket):
    m = recv_exact(socket, 8)
    value = struct.unpack('q', m)[0]
    print(colored(value, 'cyan', force_color=True))
    return value

# send double
def send_d(socket, value):
    print(colored(value, 'blue', force_color=True))
    m = struct.pack('d', value)
    socket.sendall(m)

# receive double
def rcv_d(socket):
    m = recv_exact(socket, 8)
    value = struct.unpack('d', m)[0]
    print(colored(value, 'cyan', force_color=True))
    return value

# send binary data
def send_data(socket, data):
    print(colored('sending data', 'blue', force_color=True))
    l = len(data)
    m = struct.pack('i', l) + data
    socket.sendall(m)

def rcv_data(socket):
    m = recv_exact(socket, 4)
    l = struct.unpack('i', m)[0]
    m = bytes(0)
    while len(m)<l:
        m += socket.recv(l - len(m))
    print(colored('received data', 'blue', force_color=True))
    return m







######### config files ###############

#qlinepath = '/home/vq-user/qline/'
qlinepath = '../'

networkfile = qlinepath+'config/network.json'
connection_logfile = '/tmp/log/ip_connections_to_hardware_system.log'

# make sure /tmp/log/ existists
Path("/tmp/log").mkdir(exist_ok=True)

with open(networkfile, 'r') as f:
    network = json.load(f)


########## network ###############

# connect to Bob
bob_host = network['ip']['bob_wrs']
bob_port = int(network['port']['hws'])
bob = None


def connect_to_bob(max_tries=None):
    """(Re)establish the persistent Alice->Bob command socket.

    Used at startup and to recover mid-session: a dropped Bob link (BrokenPipeError
    on send, EOF on recv) used to propagate out of the command loop and kill the
    whole hws server. On reconnect we replace the global `bob` socket; closing the
    old one makes hws_bob see EOF and loop back to accept the new connection.
    max_tries bounds the wait so a mid-session reconnect can't block the admin
    client forever (None = retry until connected, the original startup behaviour).
    Returns True on success.
    """
    global bob
    if bob is not None:
        try:
            bob.close()
        except OSError:
            pass
    bob = socket.socket()
    tries = 0
    print('trying to connect to Bob...')
    while True:
        try:
            bob.connect((bob_host, bob_port))
            return True
        except ConnectionRefusedError:
            tries += 1
            if max_tries is not None and tries >= max_tries:
                print(colored('could not reconnect to Bob', 'red', force_color=True))
                return False
            time.sleep(1)
        except OSError:
            print(colored('could not connect to Bob', 'red', force_color=True))
            return False


if not connect_to_bob():
    exit('could not connect to Bob')


# Create TCP socket for listening for commands from admin
host = network['ip']['alice']
port = int(network['port']['hws'])
server_socket = socket.socket()
server_socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
server_socket.bind((host, port))
server_socket.listen()

print(f"Server listening on {host}:{port}")


####### config functions ###########

def init(conn):
    sendc(bob, 'init')
    ctl.init_hw()
    ctl.apply_config()
    sendc(bob, 'Alice init done')
    rcvc(bob)
    sendc(conn, 'init done')



def clean(conn):
    sendc(bob, 'clean')
    ctl.clean_config()
    sendc(conn, 'clean done')

def save(conn, filename):
    sendc(bob, 'save')
    sendc(bob, filename)
    ctl.save_config(filename)
    sendc(conn, 'save done')

def load(conn, filename):
    if not os.path.isfile("/home/vq-user/config/calibration/"+filename):
        sendc(conn, 'Alice filename does not exist')
        return 
    sendc(bob, 'load')
    sendc(bob, filename)
    m = rcvc(bob)
    if m=='ok':
        ctl.load_config(filename)
        sendc(conn, 'load done')
    else:
        sendc(conn, 'Bob filename does not exist')

def free_running(conn):
    sendc(bob, 'free_running')
    m = rcvc(bob)
    sendc(conn, 'free_running done')
            
def sync_gc(conn):
    sendc(bob, 'sync_gc')
    wait_for_pps_ret()
    sendc(bob, 'go')
    Sync_Gc()
    sendc(conn, 'sync_gc done')

def compare_gc(conn):
    sendc(bob, 'compare_gc')
    gc = get_gc()
    gc_bob = rcv_d(bob)
    diff = gc - gc_bob
    difftime = diff/80e6
    print(f"GC local   : {gc}")
    print(f"GC Bob     : {gc_bob}")
    sendc(conn, f'gc difference: {diff} ({difftime} s)')



# The laser driver carries its own saved per-laser configuration -- operating
# current, current limit, TEC setpoint and protection window are programmed once
# with `ctl300.py save` and are not session state. `arm` only switches the laser
# on and enables tprot; it refuses to run on a TEC that is off or not settled.
laser_ctl = qlinepath + 'laserdriver/ctl300.py'

def set_laser(conn, nm):
    """Record which laser is patched in.

    The fiber is moved by hand, so this is the only place the software learns
    which of the two is connected. Everything wavelength-dependent reads it back
    out of tmp.txt rather than taking a parameter of its own.
    """
    update_tmp('laser', nm)
    print(colored(f'laser set to {nm} nm', 'green', force_color=True))
    if conn:
        sendc(conn, f'set_laser {nm} done')


def laser_on(conn=None, nm=None, sendresult=True):
    if nm is None:
        raise ValueError('laser_on needs a wavelength: laser_on_1310, laser_on_1510 or laser_on_1550')
    r = subprocess.run([sys.executable, laser_ctl, 'arm', '-w', str(nm)],
                       capture_output=True, text=True)
    out = (r.stdout + r.stderr).strip()
    print(out)
    if sendresult and conn:
        if r.returncode == 0:
            sendc(conn, 'laser_on done')
        else:
            last = out.splitlines()[-1] if out else f'exit {r.returncode}'
            sendc(conn, f'laser_on failed: {last}'[:200])


def laser_off(conn=None, nm=None, sendresult=True):
    """Switch the laser off, leaving the TEC at setpoint.

    `disarm` rather than `down`: the chip stays stabilised, so the next arm
    costs no TEC re-settle and successive measurements stay thermally
    comparable.  Turning the TEC off as well is `ctl300.py down`, which has to
    clear tprot first and is deliberately not wired to a one-word command.
    """
    if nm is None:
        raise ValueError('laser_off needs a wavelength: laser_off_1310, laser_off_1510 or laser_off_1550')
    r = subprocess.run([sys.executable, laser_ctl, 'disarm', '-w', str(nm)],
                       capture_output=True, text=True)
    out = (r.stdout + r.stderr).strip()
    print(out)
    if sendresult and conn:
        if r.returncode == 0:
            sendc(conn, 'laser_off done')
        else:
            last = out.splitlines()[-1] if out else f'exit {r.returncode}'
            sendc(conn, f'laser_off failed: {last}'[:200])


def qdistance(conn):
    # Which key this sweep lands in follows the patched-in laser, the same one
    # Update_Dac reads; ctl.qdistance_for_laser raises if that is not set, which
    # is what stops a sweep from overwriting the other laser's value.
    t = get_tmp()
    ctl.qdistance_for_laser(t)
    qkey = f"qdistance_{t['laser']}"
    sendc(bob, 'qdistance')
    best_q = 0.0
    max_count = 0
    prev_q = 0
    prev_count = 0
    high_th = 300
    low_th = 150

    for qd in np.arange(0.0, 1.01, 0.1):
        update_tmp(qkey, qd)
        ctl.Update_Dac()
        time.sleep(0.2)
        sendc(bob, 'get counts')
        diff_count = rcv_i(bob)
        print(f"qdistance={qd:.2f} -> counts={diff_count}")
        if diff_count > max_count:
            max_count = diff_count
            best_q = qd
        if (prev_count > high_th or max_count > high_th) and diff_count < low_th:
            break
        prev_q = qd
        prev_count = diff_count

    refined_q = best_q
    max_count = 0
    start = max(0.0, best_q - 0.075)
    end = min(1.0, best_q + 0.075)

    for qd in np.arange(start, end, 0.025):
        update_tmp(qkey, qd)
        ctl.Update_Dac()
        time.sleep(0.2)
        sendc(bob, 'get counts')
        diff_count = rcv_i(bob)
        print(f"qdistance={qd:.3f} -> counts={diff_count}")
        if diff_count > max_count:
            max_count = diff_count
            refined_q = qd

    fine_q = refined_q
    max_count = 0
    fine_start = max(0.0, refined_q - 0.02)
    fine_end = min(1.0, refined_q + 0.021)

    for qd in np.arange(fine_start, fine_end, 0.01):
        update_tmp(qkey, qd)
        ctl.Update_Dac()
        time.sleep(0.2)
        sendc(bob, 'get counts')
        diff_count = rcv_i(bob)
        print(f"qdistance={qd:.3f} -> counts={diff_count}")
        if diff_count > max_count:
            max_count = diff_count
            fine_q = qd

    update_tmp(qkey, fine_q)
    #update_default('qdistance', fine_q)
    ctl.Update_Dac()
    msg = colored(f"{fine_q:.3f} / {max_count} counts", "green")
    print(msg)
    sendc(bob, 'done')
    sendc(conn, 'qdistance done')





#def vca_per(conn, per=70):
#    sendc(bob, 'vca_per')
#    update_tmp('am_mode', 'double')
#    ctl.Update_Dac()
#
#    d = get_default()
#    vca = d['vca']
#    bias_1 = d['am_bias']
#    bias_2 = d['am2_bias']
#
#    if per == 70:
#        ctl.Set_Am_Bias(bias_1 + 0.3)
#        ctl.Set_Am2_Bias(bias_2 + 0.3)
#
#    count = 0
#    ctl.Set_Vca(5)
#    time.sleep(0.3)
#    sendc(bob, 'get counts')
#    max_count = rcv_i(bob)
#    limit = max_count * (per / 100)
#    vca = d['vca']
#    while (count < (limit - 20)) and (vca <= 5):
#        ctl.Set_Vca(round(vca, 2))
#        time.sleep(0.2)
#        sendc(bob, 'get counts')
#        count = rcv_i(bob)
#        print(count)
#
#        if count >= (limit - 20):
#            break
#
#        vca = round(vca + 0.2, 2)
#
#    if count >= (limit - 20):
#        m = colored(f"success, {vca}V / {count} cts \n", "green")
#        print(m)
#    else:
#        m = colored(f"fail, {vca}V / {count} cts \n", "red")
#        print(m)
#
#    update_tmp('vca_calib', vca)
#    #update_default('vca', max(vca - 1, 0))
#
#    ctl.Set_Am_Bias(bias_1)
#    ctl.Set_Am2_Bias(bias_2)
#
#    sendc(bob, 'done')
#    sendc(conn, 'vca_per ' + m)


# adjust vca to a target count rate


def find_vca(conn, target=3000):
    sendc(bob, 'find_vca')
    t = get_tmp()
    bias_1 = t['am_bias']
    bias_2 = t['am2_bias']

    best_count = 0
    best_v = 0
    for v in [0, 4, 8]:
      ctl.Set_Am2_Bias(v)
      time.sleep(0.2)
      sendc(bob,'get counts')
      c = rcv_i(bob)
      if c > best_count:
        best_count = c
        best_v = v

    ctl.Set_Am2_Bias(best_v)

    best_count = 0
    best_v = 0
    for v in [-5, 0, 5]:
      ctl.Set_Am_Bias(v)
      time.sleep(0.2)
      sendc(bob,'get counts')
      c = rcv_i(bob)
      if c > best_count:
        best_count = c
        best_v = v

    ctl.Set_Am_Bias(best_v)

    sendc(bob, 'get counts')
    count = rcv_i(bob)
    print("got count: ", count)
    t = get_tmp()
    vca = t['vca']
    print("got vca: ", vca)

    if count < target*0.8:
        while (count < target*0.9) and (vca <= 4.8):
            vca = round(vca + 0.2, 2)
            ctl.Set_Vca(vca)
            time.sleep(0.2)
            sendc(bob,'get counts')
            count = rcv_i(bob)
            print(count)

    elif count > target*1.3:
        while (count > target*1.1) and (vca >= 0.2):
            vca = round(vca - 0.2, 2)
            ctl.Set_Vca(vca)
            time.sleep(0.2)
            sendc(bob, 'get counts')
            count = rcv_i(bob)
            print(count)

    sendc(bob, 'done')

    if (count >= target*0.8) :
        m = colored(f"success, {vca}V / {count} cts \n", "green", force_color=True)
        print(m)
    else:
        m = colored(f"fail, {vca}V / {count} cts \n", "red", force_color=True)
        print(m)

    ctl.Set_Am_Bias(bias_1)
    ctl.Set_Am2_Bias(bias_2)
    sendc(conn, 'find_vca '+m)










# adjust vca to a percentage of max counts
def vca_per(conn, per=90):
    sendc(bob, 'vca_per')
    ctl.Set_Vca(5)
    time.sleep(0.3)
    sendc(bob, 'get counts')
    max_count = rcv_i(bob)
    counts = max_count
    vca = 5
    while counts>max_count*per/100:
        vca = round(vca - 0.2, 2)
        ctl.Set_Vca(vca)
        time.sleep(0.2)
        sendc(bob, 'get counts')
        counts = rcv_i(bob)
        final_counts = counts

    # fine tune
    vca = round(vca + 0.1, 2)
    ctl.Set_Vca(vca)
    time.sleep(0.2)
    sendc(bob, 'get counts')
    counts = rcv_i(bob)
    # if worse move back
    if counts>max_count*per/100:
        vca = round(vca - 0.1, 2)
        ctl.Set_Vca(vca)
    else:
        final_counts = counts
    
    if vca > 0.1:
        m = colored(f"success: {vca}V; {final_counts}/{max_count} cts \n", "green", force_color=True)
        print(m)
    else:
        m = colored(f"fail: {vca}V / {final_counts}/{max_count} cts \n", "red", force_color=True)
        print(m)

    sendc(bob, 'done')
    sendc(conn, 'vca_per '+m)


#def find_vca(conn, limit=3000):
#    sendc(bob, 'find_vca')
#    update_tmp('am_mode', 'double')
#    ctl.Update_Dac()
#    d = get_default()
#    bias_1 = d['am_bias']
#    bias_2 = d['am_bias_2']
#    vca = d['vca']
#
#    for offset in [0.3, 2.0, -2.0]:
#        if limit == 3000:
#            ctl.Set_Am_Bias(bias_1 + offset)
#            ctl.Set_Am_Bias_2(bias_2 + offset)
#
#        count = 0
#        vca = d['vca']
#
#        while (count < limit) and (vca <= 4.8):
#            vca = round(vca + 0.2, 2)
#            ctl.Set_Vca(vca)
#            time.sleep(0.2)
#            sendc(bob, 'get counts')
#            count = rcv_i(bob)
#            print(count)
#
#        if count >= limit:
#            break
#
#    if count >= limit:
#        m = colored(f"success, {vca}V / {count} cts \n", "green", force_color=True)
#        print(m)
#    else:
#        m = colored(f"fail, {vca}V / {count} cts \n", "red", force_color=True)
#        print(m)
#
#    update_tmp('vca_calib', vca)
#    update_default('vca', max(vca-1, 0))
#    ctl.Set_Am_Bias(bias_1)
#    ctl.Set_Am_Bias_2(bias_2)
#    sendc(bob, 'done')
#    sendc(conn, 'find_vca '+m)



# Seconds to let the modulator rest at its chosen bias before the final check.
# The AM is slow and drifts after a voltage step, so a null agreed on by scans
# that stepped straight through it is not necessarily the null it settles to.
AM_SETTLE_S = 10
# How many settle-and-recheck rounds to allow. One is not enough straight after
# an `init`: the AM is still moving then, and the null it settles to is shallow
# for tens of seconds -- measured on system2 2026-08-31, where a null that
# verified at 2.18x before the first rest read 0.96x after it, while extinction
# stayed at 30-50x the whole time. Each round rests again and re-fines, so the
# transient is waited out rather than declared a failure.
AM_SETTLE_ROUNDS = 3
# Final pass over the null, finer than the 0.1 V one before it. The +-0.2 V
# probe only asks whether the chosen bias beats its two neighbours 0.2 V away,
# which a point 0.08 V off the bottom still does, so the coarse grid could stop
# there and verify as good. Measured on qline1 2026-09-30: the scans settled on
# -0.90 and verified, while a 0.02 V sweep put the null at -0.82 with 211
# counts against 543 -- 2.6x more light leaking through at the "verified"
# bias. That leak is what then collapses the fringe on the plateau pm_shift and
# sends Best_Shift to a flank, so it is worth nine more points here.
AM_FINE_RANGE = 0.08
AM_FINE_STEP = 0.02
# The +-delta null test only means something while the counts at the null are
# optical. At a good null very little light gets through, and if the detector's
# dark counts are comparable to it the ratio is dragged towards 1 however good
# the null is -- which is how system2 read "not a null" at 0.96x on 2026-08-31
# while its extinction was 30-50x. Raising vca scales the light and not the
# dark, so the measured ratio walks back towards the true one.
AM_NULL_OVER_FLOOR = 5      # null counts wanted this far above the dark floor
AM_VCA_MAX = 4.8            # the ceiling find_vca uses
# The double/off extinction at which loop_find_am_bias calls it a success.
# The +-0.2 V probe stays as evidence and still drives the retries, but it is no
# longer what passes or fails the run: on 1310 nm the modulator's extinction is
# only 7-11x where 1510 gives 30-70x, and a null that is genuinely the best
# available there was being reported as a failure while showing double/off 7.4.
AM_MIN_DOUBLE_OFF = 2.0


def _counts():
    """One counter read. Only valid inside an open conversation with Bob."""
    sendc(bob, 'get counts')
    return rcv_i(bob)


def _dark_floor():
    """Counts with the VCA fully closed -- the darkest state reachable here.

    Not pure dark: whatever still leaks through at vca 0 is in it too, so this
    over-estimates the detector's dark rate and makes the test that uses it
    conservative rather than optimistic. The VCA is restored before returning;
    ramping down costs 0.5 s and the way back up is immediate.
    """
    vca = get_tmp()['vca']
    ctl.Set_Vca(0)
    time.sleep(0.3)
    floor = _counts()
    ctl.Set_Vca(vca)
    time.sleep(0.2)
    return floor


def _vca_above_floor(bias, floor):
    """Raise vca until the null stands AM_NULL_OVER_FLOOR clear of `floor`.

    Returns (vca, counts at the null). Stops at AM_VCA_MAX; restoring the
    caller's vca is the caller's job.
    """
    ctl.Set_Am_Bias(bias)
    time.sleep(0.2)
    vca = get_tmp()['vca']
    off = _counts()
    want = AM_NULL_OVER_FLOOR * max(floor, 1)
    while off < want and vca <= AM_VCA_MAX - 0.2:
        vca = round(vca + 0.2, 2)
        ctl.Set_Vca(vca)
        time.sleep(0.2)
        off = _counts()
    return vca, off


def _am_bias_scan(centre, range_val, step, direction):
    """Count the AM output across `centre` +- `range_val`, in `step` volts.

    Returns (bias_values, counts) in the order they were measured.

    The dwell that makes each count belong to the bias just written lives on
    Bob's side: his find_am_bias handler sleeps 0.2 s -- two of the counter's
    free-running 0.1 s windows -- before every read, which is what guarantees
    the window it returns began after the write.
    """
    counts, bias_values = [], []
    prev_count = None
    increase_count = 0
    num_points = int(2 * range_val / step) + 1

    for i in range(num_points):
        bias = round(centre + direction * (-range_val + step * i), 4)
        if bias < -10 or bias > 10:
            continue

        ctl.Set_Am_Bias(bias)
        sendc(bob, 'get counts')
        count = rcv_i(bob)
        counts.append(count)
        bias_values.append(bias)

        if prev_count is not None:
            if step == 1:
                if count <= 0.7 * counts[0]:
                    break
            else:
                if (count - prev_count) > 200:
                    increase_count += 1
                else:
                    increase_count = 0
                if increase_count >= 2:
                    break
        prev_count = count

    return bias_values, counts


def find_am_bias(conn, range_val=0.5, step=0.1, sendresult=True, max_moves=4):
    """Find the AM transmission null and record it as `am_bias_min`.

    Starts from `am_bias_min`, the last null found, rather than from whatever
    `am_bias` currently holds: `init_sda` zeroes every slow DAC channel and
    writes am_bias 0 to tmp.txt, so after an init the current value carries no
    information about where the null is, while the recorded minimum still does.

    A minimum that lands on the edge of the scan is not a minimum -- the null is
    outside the window and the scan simply ran out of range. When that happens
    the window is re-centred on that edge and the scan repeats, so the search
    walks to the null instead of stopping at its own boundary and reporting the
    boundary as the answer.
    """
    sendc(bob, 'find_am_bias')
    t = get_tmp()
    am_mode_backup = t['am_mode']
    update_tmp('am_mode', 'off')
    ctl.Update_Dac()

    centre = t.get('am_bias_min', t['am_bias'])
    # Fixed for the whole search: re-centring already walks towards the null,
    # and recomputing it per move would let the scan turn back on itself.
    direction = -1 if centre >= 0 else 1
    am_bias_opt, counts = centre, []

    for move in range(max_moves):
        bias_values, counts = _am_bias_scan(centre, range_val, step, direction)
        if not counts:
            break
        min_idx = counts.index(min(counts))
        am_bias_opt = bias_values[min_idx]
        edge = min_idx in (0, len(counts) - 1)
        at_limit = am_bias_opt <= -10 + step or am_bias_opt >= 10 - step
        print(f"scan around {centre}: min {min(counts)} at {am_bias_opt}"
              f"{' (on the edge of the scan)' if edge else ''}")
        if not edge or at_limit or move == max_moves - 1:
            break
        # The null is beyond this window; look again from where the scan stopped.
        centre = am_bias_opt

    ctl.Set_Am_Bias(am_bias_opt)
    update_tmp('am_bias_min', am_bias_opt)
    # Record it as the current bias too, not just as the minimum. The DAC is
    # now at am_bias_opt, so a tmp.txt that still shows the previous value is
    # simply wrong: mon and hw report it, `save`/`load` carry it, and it sent
    # this session chasing an AM null that was not where tmp said it was.
    update_tmp('am_bias', am_bias_opt)
    sendc(bob, 'done')
    update_tmp('am_mode', am_mode_backup)
    ctl.Update_Dac()
    if sendresult:
        sendc(conn, 'find_am_bias done')
    print(f"Min count: {min(counts) if counts else 'none'}, "
          f"optimal bias: {am_bias_opt}\n")
    return am_bias_opt


def verify_am_bias(conn, sendresult=True, delta=0.2, min_ratio=2.0,
                   lift_vca=True):
    """Check that `am_bias` really sits in the transmission null.

    The test is that both neighbours a small step away are brighter, because
    that is what "this is the null" means. Comparing against a point 2 V away
    cannot say it: on a monotonic slope -- which is exactly what a search that
    stopped at the edge of its range returns -- a 2 V step is always far
    brighter, so that test passed the one case it needed to catch, certifying a
    bias 26x off the null as good.

    The far point is still measured, because the on/off ratio it gives is the
    extinction figure worth logging; it just no longer decides the verdict.
    """
    sendc(bob, 'verify_am_bias')
    t = get_tmp()
    am_mode_backup = t['am_mode']
    bias = t['am_bias']
    vca_backup = t['vca']

    update_tmp('am_mode', 'off')
    ctl.Update_Dac()
    time.sleep(0.2)

    def count_at(v):
        ctl.Set_Am_Bias(max(-10, min(10, round(v, 4))))
        sendc(bob, 'get counts')
        return rcv_i(bob)

    # Get the null clear of the dark counts before judging it, otherwise a
    # perfectly good null reads as a shallow one -- see AM_NULL_OVER_FLOOR.
    floor, vca_used = None, vca_backup
    if lift_vca:
        floor = _dark_floor()
        vca_used, _ = _vca_above_floor(bias, floor)
        if vca_used != vca_backup:
            print(f"dark floor {floor} counts; vca {vca_backup} -> {vca_used} "
                  f"to lift the null clear of it")

    count_off = count_at(bias)
    count_lo = count_at(bias - delta)
    count_hi = count_at(bias + delta)
    count_ref = count_at(bias + 2 if bias + 2 <= 10 else bias - 2)
    sendc(bob, 'done')

    local = min(count_lo, count_hi) / max(count_off, 1)
    ratio = count_ref / max(count_off, 1)
    result = local >= min_ratio

    # Say what the null was judged against: a ratio measured with the null only
    # just above the dark floor means something quite different from the same
    # ratio measured well clear of it.
    ctx = (f", floor {floor} at vca {vca_used}" if floor is not None else "")
    if result:
        m = colored(f"success: ref/off = {ratio:.2f} ({count_ref}/{count_off}), "
                    f"+-{delta} V gives {count_lo}/{count_hi}{ctx} \n",
                    "green", force_color=True)
    else:
        m = colored(f"fail: {bias} is not a null -- +-{delta} V gives "
                    f"{count_lo}/{count_hi} against {count_off}, only "
                    f"{local:.2f}x. ref/off = {ratio:.2f}{ctx} \n",
                    "yellow", force_color=True)

    ctl.Set_Am_Bias(bias)
    if lift_vca and vca_used != vca_backup:
        ctl.Set_Vca(vca_backup)
    update_tmp('am_mode', am_mode_backup)
    ctl.Update_Dac()

    if sendresult:
        sendc(conn, 'verify_am_bias ' + m)
    print(m)
    return result, count_ref, count_off


def loop_find_am_bias(conn):
    sendc(bob, 'find_am_bias')
    t = get_tmp()
    bias_2 = t['am2_bias']

    best_count = 0
    best_v = 0
    for v in [0, 4, 8]:
      ctl.Set_Am2_Bias(v)
      time.sleep(0.2)
      sendc(bob,'get counts')
      c = rcv_i(bob)
      if c > best_count:
        best_count = c
        best_v = v

    ctl.Set_Am2_Bias(best_v)
    sendc(bob, 'done')

    # Coarse then fine, always: the coarse step is 0.2 V and the null is
    # narrower than that, so the coarse pass locates the right volt and the fine
    # pass finds the bottom. Gating the fine pass on the coarse result being bad
    # is what let a coarse scan that stopped at the edge of its own range stand
    # as the answer.
    find_am_bias(conn, 0.8, step=0.2, sendresult=False)
    am_bias_opt = find_am_bias(conn, 0.3, step=0.1, sendresult=False)
    result, count_double, count_off = verify_am_bias(conn, sendresult=False)
    ratio = count_double / count_off

    if not result:
        find_am_bias(conn, 20, step=1, sendresult=False)
        find_am_bias(conn, 1, step=0.2, sendresult=False)
        am_bias_opt = find_am_bias(conn, 0.3, step=0.1, sendresult=False)
        result, count_double, count_off = verify_am_bias(conn, sendresult=False)
        ratio = count_double / count_off

    # Every count above was read off an AM that had not finished settling: it
    # keeps moving for seconds after a bias step, so the scans agree on a null
    # that can sit a little off once it has come to rest. Let it rest at the
    # chosen bias and ask again, and re-fine from there if it has moved. The
    # dwell is here rather than inside `_am_bias_scan` because paying it per
    # point would make the scans minutes long to correct only the final value.
    for attempt in range(AM_SETTLE_ROUNDS):
        print(f"letting the modulator settle for {AM_SETTLE_S} s before "
              f"rechecking ({attempt + 1}/{AM_SETTLE_ROUNDS})")
        time.sleep(AM_SETTLE_S)
        result, count_double, count_off = verify_am_bias(conn, sendresult=False)
        if result:
            break
        print(colored("the null moved while the modulator settled; re-fining",
                      "yellow", force_color=True))
        find_am_bias(conn, 0.3, step=0.1, sendresult=False)

    # Settled now, so the fine pass measures the null the modulator actually
    # rests in rather than one it was still moving through.
    find_am_bias(conn, AM_FINE_RANGE, step=AM_FINE_STEP, sendresult=False)
    result, count_double, count_off = verify_am_bias(conn, sendresult=False)
    ratio = count_double / max(count_off, 1)

    # Everything above still chases a real null -- the retries and the settle
    # rounds are all driven by the +-0.2 V probe. Only the verdict changes: the
    # run passes on the extinction it actually achieved. The probe's answer is
    # kept in the message, because a good ratio at a bias that is not on the
    # null is exactly what the probe was added to make visible.
    on_null = result
    result = ratio >= AM_MIN_DOUBLE_OFF
    note = "" if on_null else (f", but the +-0.2 V probe says {get_tmp()['am_bias']} "
                               f"is not the bottom of the null")
    if result:
        m = colored(f"success: double/off = {ratio:.2f} ({count_double}/{count_off})"
                    f"{note}\n", "green", force_color=True)
    else:
        m = colored(f"fail double/off = {ratio:.2f} ({count_double}/{count_off}), "
                    f"below {AM_MIN_DOUBLE_OFF}{note}\n", "yellow", force_color=True)
        if count_off > 3500:
           print(colored("Run the find_vca function or manually reduce the power (manual attenuator) before retrying.", "red",force_color=True))
    print(m)
    ctl.Set_Am2_Bias(bias_2)
    sendc(conn, 'loop_find_am_bias ' + m)







def loop_find_gates(conn):
    for global_attempt in range(2):
        ad(conn, sendresult=False)
        find_sp(conn, sendresult=False)
        ad(conn, sendresult=False)

        max_retries = 1
        for attempt in range(max_retries):
            result, pic = verify_gates(conn, sendresult=False)
            if result:
                send_data(conn, pic)
                m = colored("success: good gates found \n", "green", force_color=True)
                sendc(conn, 'loop_find_gates '+m)
                return 
            print(colored(f"verify_gates failed retrying...", "yellow", force_color=True))

        print(colored(f"verify_gates failed after {max_retries} retries, restarting find_gate sequence...", "red", force_color=True))

    send_data(conn, pic)
    m = colored(f"verify_gates failed", "red", force_color=True)
    sendc(conn, 'loop_find_gates '+m)




#########################################################################
def find_gates(conn, sendresult=True, force=False, freeze=False):
    """Place both gates from the interferometer geometry Bob measures.

    Bob leads the exchange: he asks for each modulator state he needs and Alice
    answers, so a new measurement step is a change on his side only.  What comes
    back is a qdistance and an am_shift computed from t1 and t2 rather than
    searched for, which is why this replaces `ad` -> `find_sp` -> `ad` ->
    `verify_gates` rather than wrapping it.

    Alice keeps ownership of her own settings throughout: `qdistance` lands in
    the key of the laser actually patched in, and the decoy modulator is parked
    for the measurement and put back afterwards.
    """
    t = get_tmp()
    ctl.qdistance_for_laser(t)          # refuses if `laser` is not set
    qkey = f"qdistance_{t['laser']}"
    am2_backup = t['am2_mode']
    update_tmp('am2_mode', 'off')
    ctl.Update_Decoy()

    sendc(bob, 'find_gates_freeze' if freeze else
               'find_gates_force' if force else 'find_gates')
    pic = b''
    m = ''
    try:
        while True:
            m = rcvc(bob)
            if m.startswith('done'):
                pic = rcv_data(bob)
                break

            reply = 'ok'
            if m == 'laser':
                reply = str(t['laser'])
            elif m == 'am_edge':
                reply = get_tmp().get('am_edge') or gen_seq.DEFAULT_EDGE
            elif m.startswith('set_am_edge '):
                # Bob re-imposes the edge frozen for this laser: it is a
                # property of the system's pulse generator, and a --clean
                # resets tmp.txt to the default one.
                name = m.split()[1]
                if name in gen_seq.EDGES:
                    update_tmp('am_edge', name)
                    ctl.Update_Dac()
                    time.sleep(0.2)
                else:
                    reply = 'unknown edge'
            elif m.startswith('report '):
                print(colored('bob: ' + m[len('report '):], 'cyan', force_color=True))
            elif m.startswith('am_shift '):
                update_tmp('am_shift', int(m.split()[1]) % 640)
                ctl.Update_Dac()
                time.sleep(0.2)
            elif m.startswith('qdistance '):
                update_tmp(qkey, float(m.split()[1]))
                ctl.Update_Dac()
                time.sleep(0.2)
            elif m.startswith('am '):
                update_tmp('am_mode', m.split()[1])
                ctl.Update_Dac()
                time.sleep(0.2)
            else:
                reply = 'unknown request'
            sendc(bob, reply)
    finally:
        update_tmp('am2_mode', am2_backup)
        ctl.Update_Decoy()

    status = m[len('done '):] if m.startswith('done ') else 'fail: no result'
    colour = 'green' if status.startswith('success') else 'red'
    out = colored('find_gates ' + status + ' \n', colour, force_color=True)
    print(out)
    if sendresult:
        send_data(conn, pic)
        sendc(conn, out)
    return status.startswith('success'), pic


def loop_find_gates_new(conn):
    """find_gates, retried once -- the retry is only ever worth one attempt.

    A failure here is a wrong measurement, not a search that landed badly, so
    repeating it only helps when something was still settling (the am null
    drifts within a session).  Two attempts, then report.
    """
    for attempt in range(2):
        ok, pic = find_gates(conn, sendresult=False)
        if ok:
            send_data(conn, pic)
            sendc(conn, colored('loop_find_gates success: gates placed \n',
                                'green', force_color=True))
            return
        print(colored(f'find_gates attempt {attempt + 1} failed', 'yellow',
                      force_color=True))
    send_data(conn, pic)
    sendc(conn, colored('loop_find_gates fail: gates not placed \n', 'red',
                        force_color=True))


def find_am2_bias(conn, range_val=0.5, step=0.1, sendresult=True):
    sendc(bob, 'find_am2_bias')
    t = get_tmp()
    bias_default = t['am2_bias']
    am2_mode_backup = t['am2_mode']

    update_tmp('am2_mode', 'off')
    ctl.Update_Dac()
    counts = []
    bias_values = []

    num_points = int(2 * range_val / step) + 1
    prev_count = None
    increase_count = 0

    if bias_default >= 0:
        direction = -1
    else:
        direction = 1

    for i in range(num_points):
        # Same span and rounding as am_bias: the AM2 bias line runs -10..10 V
        # like AM1's and `Set_Am2_Bias` has always accepted that, so clamping
        # the search at 0 threw away half the range -- which mattered most for
        # the `range_val=20` recovery pass, whose whole point is to sweep the
        # full span. Rounding keeps values like 4.8999999999999995 out of
        # tmp.txt.
        bias = round(bias_default + direction * (-range_val + step * i), 4)
        if bias < -10 or bias > 10:
            continue

        ctl.Set_Am2_Bias(bias)
        sendc(bob, 'get counts')
        count = rcv_i(bob)
        counts.append(count)
        bias_values.append(bias)

        if prev_count is not None:
            if step == 1:
                if count <= 0.7 * counts[0]:
                    break
            else:
                if (count - prev_count) > 200:
                    increase_count += 1
                else:
                    increase_count = 0
                if increase_count >= 2:
                    break
        prev_count = count

    min_counts = min(counts)
    min_idx = counts.index(min_counts)
    am2_bias_opt = bias_values[min_idx]

    ctl.Set_Am2_Bias(am2_bias_opt)
    sendc(bob, 'done')

    update_tmp('am2_mode', am2_mode_backup)
    ctl.Update_Dac()

    if sendresult:
        sendc(conn, 'find_am2_bias done')

    print(f"Min count: {min_counts}, optimal am2_bias: {am2_bias_opt}\n")
    return am2_bias_opt



def verify_am2_bias(conn, sendresult=True):
    sendc(bob, 'verify_am2_bias')
    t = get_tmp()
    am2_mode_backup = t['am2_mode']

    update_tmp('am2_mode', 'off')
    ctl.Update_Dac()
    time.sleep(0.2)

    sendc(bob, 'get counts')
    count_off = rcv_i(bob)

    bias = t['am2_bias']
    if bias + 2 <= 10:
        am2_final = bias + 2
    else:
        am2_final = bias - 2

    ctl.Set_Am2_Bias(am2_final)
    ctl.Update_Dac()
    time.sleep(0.2)

    sendc(bob, 'get counts')
    count_ref = rcv_i(bob)

    ratio = count_ref / count_off
    if ratio >= 1.5:
        m = colored(f"success: ref/off = {ratio:.2f} ({count_ref}/{count_off}) \n", "green", force_color=True)
        result = True
    else:
        m = colored(f"fail ref/off = {ratio:.2f} ({count_ref}/{count_off}) \n", "yellow", force_color=True)
        result = False

    ctl.Set_Am2_Bias(bias)
    update_tmp('am2_mode', am2_mode_backup)
    ctl.Update_Dac()

    if sendresult:
        sendc(conn, 'verify_am2_bias ' + m)

    print(m)
    return result, count_ref, count_off


def loop_find_am2_bias(conn, x=2):

    sendc(bob, 'find_am2_bias')
    t = get_tmp()
    bias_1 = t['am_bias']
    bias_2 = t['am2_bias_min']
    best_count = 0
    best_v = 0
    for v in [-5, 0, 5]:
      ctl.Set_Am_Bias(v)
      time.sleep(0.2)
      sendc(bob,'get counts')
      c = rcv_i(bob)
      if c > best_count:
        best_count = c
        best_v = v

    ctl.Set_Am_Bias(best_v)
    ctl.Set_Am2_Bias(bias_2)
    sendc(bob, 'done')

    am2_bias_opt = find_am2_bias(conn, 0.8, step=0.2, sendresult=False)
    result, count_double, count_off = verify_am2_bias(conn, sendresult=False)

    ratio = count_double / count_off

    if ratio < 5:
        am2_bias_opt = find_am2_bias(conn, 0.3, step=0.1, sendresult=False)
        result, count_double, count_off = verify_am2_bias(conn, sendresult=False)
        ratio = count_double / count_off

    if not result:
        am2_bias_opt = find_am2_bias(conn, 20, step=1, sendresult=False)
        am2_bias_opt = find_am2_bias(conn, 1, step=0.2, sendresult=False)

        result, count_double, count_off = verify_am2_bias(conn, sendresult=False)
        ratio = count_double / count_off

        if ratio < 5:
            am2_bias_opt = find_am2_bias(conn, 0.3, step=0.1, sendresult=False)
            result, count_double, count_off = verify_am2_bias(conn, sendresult=False)
            ratio = count_double / count_off

    if result:
        m = colored(f"success: fake_rng/off = {ratio:.2f} ({count_double}/{count_off})\n", "green", force_color=True)
        update_tmp('am2_bias_min', round(am2_bias_opt,2) )
        if am2_bias_opt + x <= 10:
            am2_final = round(am2_bias_opt + x, 2)
        else:
            am2_final = round(am2_bias_opt - x, 2)
        ctl.Set_Am2_Bias(am2_final)
        ctl.Update_Dac()
    else:
        m = colored(f"fail fake_rng/off = {ratio:.2f} ({count_double}/{count_off})\n", "yellow", force_color=True)
        if count_off > 3500:
           print(colored("Run the find_vca function or manually reduce the power (manual attenuator) before retrying.", "red",force_color=True))

    print(m)
    ctl.Set_Am_Bias(bias_1)
    sendc(conn, 'loop_find_am2_bias ' + m)




##########################################################################










def pol_bob(conn):
    sendc(bob, 'pol_bob')
    rcvc(bob)
    sendc(conn, 'pol_bob done')



def ad(conn, sendresult=True):
    sendc(bob, 'ad')
    update_tmp('am_mode', 'off')
    ctl.Update_Dac()
    rcvc(bob)
    update_tmp('am_mode', 'double')
    ctl.Update_Dac()
    time.sleep(0.2)
    #rcvc(bob)
    if sendresult:
        sendc(conn, 'ad done')


def _recent_qber(n=3):
    """Mean QBER of the last `n` completed rounds, read from history.

    Costs nothing and needs no waiting -- the rounds already happened. Used for
    the 'before' side of a gate move so the common no-move path stays cheap
    (waiting for 3 fresh rounds here cost ~35 s on EVERY autotune cycle).
    """
    try:
        with open('/tmp/node_stats.csv') as f:
            lines = [l for l in f.read().splitlines() if l.strip()][-n:]
        vals = [float(l.split(';')[1]) for l in lines if len(l.split(';')) >= 2]
        return sum(vals) / len(vals) if vals else None
    except (OSError, ValueError):
        return None


def _fresh_qber(n=3, timeout=90):
    """Mean of the next `n` DISTINCT live QBER values, or None on timeout.

    Same wait-for-a-new-round trick adjust_am_qber uses: ctl.read_qber() keeps
    returning the last round's value, so we watch for it to change rather than
    sampling a stale number. Only used AFTER a move, where we genuinely need
    post-change rounds.
    """
    vals = []
    last = None
    deadline = time.time() + timeout
    while len(vals) < n and time.time() < deadline:
        q = ctl.read_qber()
        if q is not None and q != last:
            if last is not None:
                vals.append(q)
            last = q
        time.sleep(0.1)
    return sum(vals) / len(vals) if vals else None


# A move must not make things worse by more than this (relative) before we undo it.
GATE_QBER_REGRESS = 0.15


def scan_gate(conn, sendresult=True):
    """Put Bob's physical SPD gate where the pulse comb actually is.

    Alice has to be carving while Bob scans, so am_mode goes to double first and
    Update_Dac runs before Bob is told to start.
    """
    update_tmp('am_mode', 'double')
    ctl.Update_Dac()
    time.sleep(0.2)
    sendc(bob, 'scan_gate')
    m = rcvc(bob)
    print(colored('scan_gate ' + m, 'cyan', force_color=True))
    if sendresult:
        sendc(conn, 'scan_gate ' + m)
    return m


def check_gate_edge(conn):
    """Ask Bob to check its physical SPD gate placement, and VERIFY any move.

    Alice does not touch her am/pm settings here (unlike ad() or
    adjust_soft_gates): Bob measures live click counts, which are only
    meaningful under the conditions the link normally runs in.

    Bob decides using click0+click1, which is a proxy -- a good one for catching
    a grossly misplaced gate, but NOT a reliable stand-in for QBER at fine
    scales, and the counts response changes as pol/soft-gates re-tune around
    whatever gate is current. So whenever Bob actually MOVES the gate we check
    the real QBER before and after and undo the move if it regressed. That makes
    an automatic move on a production link defensible: the proxy proposes, live
    QBER disposes.
    """
    before = _recent_qber()          # from history: free, no waiting
    sendc(bob, 'check_gate_edge')
    m = rcvc(bob)

    if not m.startswith('MOVED') or before is None:
        sendc(conn, 'check_gate_edge ' + m)
        return

    # 'MOVED gate <old> -> <new> ps (...)'
    try:
        old_ps = int(m.split()[2])
    except (IndexError, ValueError):
        sendc(conn, 'check_gate_edge ' + m + ' [qber unverified: cannot parse]')
        return

    after = _fresh_qber()
    if after is None:
        sendc(conn, 'check_gate_edge ' + m + f' [qber unverified: no rounds; before={before:.4f}]')
        return

    if after > before * (1 + GATE_QBER_REGRESS):
        sendc(bob, 'set_gate_delay')
        send_i(bob, old_ps)
        rcvc(bob)
        sendc(conn, f'check_gate_edge REVERTED to {old_ps} ps: '
                    f'QBER {before:.4f} -> {after:.4f} (worse)')
    else:
        sendc(conn, 'check_gate_edge ' + m + f' [QBER {before:.4f} -> {after:.4f}]')


def find_sp(conn, sendresult=True):
    sendc(bob, 'find_sp')
    #1.Send single pulse, am_shift 0
    update_tmp('am_shift', 0)
    update_tmp('am_mode', 'single')
    ctl.Update_Dac()
    #2. Receive am_shift value from Bob
    am_shift = rcv_i(bob)
    update_tmp('am_shift', am_shift)
    update_tmp('am_mode', 'single64')
    ctl.Update_Dac()
    coarse_shift = rcv_i(bob)

    am_shift = (am_shift + coarse_shift) % 640
    print("updating am_shift to", am_shift)
    update_tmp('am_shift', am_shift)
    ctl.Update_Dac()
    if sendresult:
        sendc(conn, 'find_sp done')


def verify_gates(conn, sendresult=True):
    sendc(bob, 'verify_gates')
    print(colored('verify_gates', 'cyan', force_color=True))
    update_tmp('am_mode', 'off')
    ctl.Update_Dac()
    rcvc(bob)
    update_tmp('am_mode', 'double')
    ctl.Update_Dac()
    pic = rcv_data(bob)
    status = rcvc(bob)
    if status == "success":
        m = colored("success: good gates found \n", "green", force_color=True)
        print(m)
        result = True
    else:
        m = colored("fail: bad gates \n", "red", force_color=True)
        print(m)
        result = False
    if sendresult:
        send_data(conn, pic)
        sendc(conn, 'verify_gates '+m)
    return result, pic


def fs_b(conn):
    sendc(bob, 'fs_b')
    backup = ctl.backup_params_alice()
    t = get_tmp()
    t['am_mode'] = 'double'
    t['pm_mode'] = 'off'
    save_tmp(t)
    ctl.Update_Dac()
    pm_shift = rcv_i(bob)
    if pm_shift != 1000:
        m = colored("Success: Shift_Bob found\n", "green", force_color=True)
        print(m)
    else:
        m = colored("Fail: pm_shift_Bob is None\n", "red", force_color=True)
        print(m)
    ctl.restore_params_alice(backup)
    sendc(conn, 'fs_b '+m)


def fs_a(conn):
    sendc(bob, 'fs_a')
    backup = ctl.backup_params_alice()
    t = get_tmp()
    t['am_mode'] = 'double'
    t['pm_mode'] = 'seq64'
    save_tmp(t)
    #d = get_default()
    pm_shift_coarse = (t['pm_shift']//10) * 10
    for s in range(10):
        t['pm_shift'] = pm_shift_coarse + s
        save_tmp(t)
        ctl.Update_Dac()
        time.sleep(0.1)
        sendc(bob, 'download data')
        rcvc(bob)
    pm_shift = rcv_i(bob)
    hp = rcv_d(bob)
    # Bob keeps system_constants.json, so he holds Alice's k2 too and sends it
    # with the half period. 1.0 on a system that has never been measured.
    k2 = rcv_d(bob)
    if pm_shift != 1000:
        update_tmp('pm_shift', pm_shift_coarse + pm_shift)
        ctl.Update_Dac()
        m = colored("success: Shift_Alice found\n", "green", force_color=True)
        print(m)
    else:
        m = colored("fail: pm_shift_Alice is None\n", "red", force_color=True)
        print(m)
    update_tmp('angle0', 0)
    update_tmp('angle1', hp)
    update_tmp('angle2', -k2*hp)
    update_tmp('angle3', 2*hp)
    ctl.Update_Dac()
    if k2 != 1.0:
        print(f"alice angle2 = -{k2} x angle1 (frozen)")
    ctl.restore_params_alice(backup)
    sendc(conn, 'fs_a '+m)


def fd_b(conn):
    sendc(bob, 'fd_b')
    backup = ctl.backup_params_alice()
    update_tmp('am_mode', 'double')
    update_tmp('pm_mode', 'fake_rng')
    update_tmp('insert_zeros', 'off')
    ctl.Write_To_Fake_Rng(gen_seq.seq_rng_zeros())
    ctl.Update_Dac()
    rcvc(bob)
    ctl.restore_params_alice(backup)
    sendc(conn, 'fd_b done')

def fd_b_long(conn):
    sendc(bob, 'fd_b_long')
    backup = ctl.backup_params_alice()
    update_tmp('am_mode', 'double')
    update_tmp('pm_mode', 'fake_rng')
    update_tmp('insert_zeros', 'off')
    ctl.Write_To_Fake_Rng(gen_seq.seq_rng_zeros())
    ctl.Update_Dac()
    rcvc(bob)
    ctl.restore_params_alice(backup)
    sendc(conn, 'fd_b_long done')

def fd_a(conn):
    sendc(bob, 'fd_a')
    backup = ctl.backup_params_alice()

    update_tmp('pm_mode', 'fake_rng')
    update_tmp('am_mode', 'double')
    update_tmp('insert_zeros', 'off')
    ctl.Write_To_Fake_Rng(gen_seq.seq_rng_single())
    ctl.Update_Dac()
    fiber_delay = rcv_i(bob)
    t = get_tmp()
    t['fiber_delay_mod'] = fiber_delay
    t['fiber_delay'] = (fiber_delay-1)%80 + t['fiber_delay_long']
    save_tmp(t)
    ctl.restore_params_alice(backup)
    sendc(conn, 'fd_a done')

def fd_a_long(conn):
    sendc(bob, 'fd_a_long')
    backup = ctl.backup_params_alice()
    t = get_tmp()
    t['pm_mode'] = 'fake_rng'
    t['am_mode'] = 'double'
    t['insert_zeros'] = 'off'
    save_tmp(t)
    ctl.Write_To_Fake_Rng(gen_seq.seq_rng_block1())
    ctl.Update_Dac()
    send_i(bob, t['fiber_delay_mod'])
    fiber_delay_long = rcv_i(bob)
    t = get_tmp()
    t['fiber_delay_long'] = fiber_delay_long
    t['fiber_delay'] = t['fiber_delay_mod'] + fiber_delay_long*80 
    t['decoy_fiber_delay'] = t['fiber_delay'] - 25
    save_tmp(t)
    ctl.restore_params_alice(backup)
    sendc(conn, 'fd_a_long done')


def _fz_b():
    """One fz_b pass. Returns True if Bob moved his zero_pos.

    Bob answers 'ok <zero_pos> <moved>'; a Bob that only says 'ok' is taken as
    not having moved, which is what a single fz_b always assumed.
    """
    sendc(bob, 'fz_b')
    backup = ctl.backup_params_alice()
    update_tmp('am_mode', 'double')
    update_tmp('pm_mode', 'fake_rng')
    update_tmp('insert_zeros', 'off')
    ctl.Write_To_Fake_Rng(gen_seq.seq_rng_zeros())
    ctl.Update_Dac()
    reply = rcvc(bob).split()
    update_tmp('insert_zeros', 'on')
    ctl.Write_To_Fake_Rng(gen_seq.seq_rng_zeros())
    ctl.Update_Dac()
    ctl.restore_params_alice(backup)
    return len(reply) == 3 and reply[2] == '1'


def fz_b(conn):
    _fz_b()
    sendc(conn, 'fz_b done')


# fz_a judges Alice's zero_pos against Bob's current one, and fz_b then moves
# Bob's. From settled values neither moves, but from a reset pair (a --clean
# puts both at 0) fz_a can accept a position that only agrees with Bob's stale
# 0, fz_b then moves Bob, and the pair no longer matches: QBER 50 % (qline1,
# 2026-09-29). Repeating both until neither moves lets them agree, whatever
# the laser; it costs nothing when they were already settled.
FZ_ROUNDS = 4


def fz(conn):
    for i in range(FZ_ROUNDS):
        moved_a = _fz_a()
        moved_b = _fz_b()
        print(f"fz round {i + 1}: alice {'moved' if moved_a else 'kept'} "
              f"zero_pos {get_tmp()['zero_pos']}, bob {'moved' if moved_b else 'kept'}")
        if not moved_a and not moved_b:
            sendc(conn, f'fz done: zero_pos pair settled after {i + 1} round(s)')
            return
    sendc(conn, colored(f'fz fail: zero_pos still moving after {FZ_ROUNDS} rounds',
                        'red', force_color=True))


def fz_a(conn):
    _fz_a()
    sendc(conn, 'fz_a done')


def _fz_a():
    """One fz_a pass. Returns True if Alice's zero_pos changed."""
    sendc(bob, 'fz_a')
    backup = ctl.backup_params_alice()
    #d = get_default()
    t = get_tmp()
    t['am_mode'] = 'double'
    t['pm_mode'] = 'fake_rng'
    t['insert_zeros'] = 'on'
    #t['zero_pos'] = d['zero_pos']
    save_tmp(t)
    ctl.Write_To_Fake_Rng(gen_seq.seq_rng_all_one())
    ctl.Update_Dac()

    t = get_tmp()
    initial_zero_pos = t['zero_pos']

    sendc(bob, 'get ratio')
    ratio = rcv_d(bob)
    if ratio > 3:
        zero_pos = initial_zero_pos
        print(f"Initial zero_pos {initial_zero_pos} is good, ratio={ratio:.2f}")
    else:
        max_ratio = ratio
        best_zero_pos = initial_zero_pos
        for zp in range(16):
            t['zero_pos'] = zp
            save_tmp(t)
            ctl.Update_Dac()
            time.sleep(0.2)
            sendc(bob, 'get ratio')
            ratio = rcv_d(bob)

            if ratio > 3:
                zero_pos = zp
                print(f"Found zero_pos {zp} with good ratio={ratio:.2f}")
                break

            if ratio > max_ratio:
                max_ratio = ratio
                best_zero_pos = zp
        else:
            zero_pos = best_zero_pos
            print(f"Best zero_pos found after full scan: {zero_pos}, ratio={max_ratio:.2f}")
    sendc(bob, 'ok')
    update_tmp('zero_pos', zero_pos)
    #update_default('zero_pos', zero_pos)
    ctl.Update_Dac()
    rcvc(bob)
    ctl.restore_params_alice(backup)
    return zero_pos != initial_zero_pos







def set_angles_a(conn):
    sendc(bob, 'set_angles_a')

    base_angles = [0, 0.18, -0.18, 0.36]

    t = get_tmp()
    t['am_mode'] = 'double'
    t['pm_mode'] = 'true_rng'
    t['insert_zeros'] = 'on'
    t['zero_pos'] = d['zero_pos']
    save_tmp(t)
    ctl.Write_To_Fake_Rng(gen_seq.seq_rng_all_one())
    update_tmp('angle0', base_angles[0])
    update_tmp('angle1', base_angles[1])
    update_tmp('angle2', base_angles[2])
    update_tmp('angle3', base_angles[3])
    ctl.Update_Dac()

    best_angle1 = base_angles[1]
    max_count = -1

    for delta in np.arange(-0.2, 0.21, 0.1):
        angle1 = base_angles[1] + delta
        update_tmp('angle1', angle1)
        ctl.Update_Dac()
        time.sleep(0.2)
        sendc(bob, 'get counts')
        count = rcv_i(bob)
        if count > max_count:
            max_count = count
            best_angle1 = angle1

    angle0 = 0.0
    angle1 = best_angle1
    angle2 = -angle1
    angle3 = 2 * angle1

#    update_tmp('angle0', angle0)
#    update_tmp('angle1', angle1)
#    update_tmp('angle2', angle2)
#    update_tmp('angle3', angle3)
#    ctl.Update_Dac()

    sendc(bob, 'done')
    sendc(conn, 'set_angles_a done')




def adjust_am(conn):
    sendc(bob, 'adjust_am')
    t = get_tmp()
    t['am_mode'] = 'double'
    t['pm_mode'] = 'true_rng'
    t['insert_zeros'] = 'on'
    save_tmp(t)
    ctl.Update_Dac()

    am_tmp = t['am_bias']

    best_am = am_tmp
    best_count = -1

    for delta in [-0.15, -0.1,-0.05, 0, 0.05,0.1,0.15]:
        am_test = round(am_tmp + delta, 2)
        ctl.Set_Am_Bias(am_test)
        time.sleep(0.2)
        sendc(bob, 'get counts')
        count = rcv_i(bob)

        print(f" Count for AM {am_test:.2f}: {count}")

        if count > best_count:
            best_count = count
            best_am = am_test

    print(f" Best AM found: {best_am:.2f} with count {best_count}")
    ctl.Set_Am_Bias(best_am)

    sendc(bob, 'done')
    sendc(conn, 'adjust_am done')






def adjust_am_qber(conn):
    sendc(bob, 'adjust_am_qber')

    t = get_tmp()
    am_tmp = t['am_bias']

    best_am = am_tmp
    lowest_qber = 1e9

    last_qber = None
    increase_count = 0

    for delta in [-0.05, -0.025, 0, 0.025, 0.05]:
        am_test = round(am_tmp + delta, 2)

        ctl.Set_Am_Bias(am_test)

        stable_qber = None

        while True:
            time.sleep(0.1)
            qber = ctl.read_qber()

            if qber is None:
                continue

            if stable_qber is None:
                stable_qber = qber
            elif abs(qber - stable_qber) > 1e-6:
                stable_qber = qber
                break

        print(f"AM {am_test:.2f} → QBER {stable_qber:.6f}")

        if stable_qber < lowest_qber:
            lowest_qber = stable_qber
            best_am = am_test

        if last_qber is not None:
            if stable_qber > last_qber:
                increase_count += 1
            else:
                increase_count = 0

        if increase_count >= 2:
            break

        last_qber = stable_qber

    print(f"Best AM: {best_am} with QBER {lowest_qber:.6f}")

    ctl.Set_Am_Bias(best_am)

    sendc(bob, 'done')
    sendc(conn, 'adjust_am_qber done')








def adjust_soft_gates(conn):
    sendc(bob, 'adjust_soft_gates')
    backup = ctl.backup_params_alice()
    t = get_tmp()
    t['pm_mode'] = 'true_rng'
    t['insert_zeros'] = 'on'
    save_tmp(t)
    ctl.Update_Dac()
    rcvc(bob)
    ctl.restore_params_alice(backup)
    sendc(conn, 'adjust_soft_gates done')



def set_soft_gates(conn):
    t = get_tmp()
#    pm_mode = t['pm_mode']

#    t['pm_mode'] = 'fake_rng'
    save_tmp(t)
    ctl.Write_To_Fake_Rng(gen_seq.seq_rng_random())
    ctl.Update_Dac()
    time.sleep(0.2)
    sendc(bob, 'set_soft_gates')

    rcvc(bob)
#    t['pm_mode'] = pm_mode
    save_tmp(t)
    ctl.Update_Dac()

    sendc(conn, 'set_soft_gates_done')




# 3 sigma of Bob's averaged click0+click1 at the qline1 rate; see the note next
# to adjust_angles_a in hws_bob.py.
ANGLE_COUNT_MARGIN = 65


def adjust_angles_a(conn):
    # click0+click1 does not depend on angle1: sweeping it 0.15..0.40 on qline1
    # left the sum inside 2535..2557 while the QBER moved by ten points. This
    # can confirm an angle, never find one, so the margin below keeps a call
    # that measured nothing from moving it anyway.
    sendc(bob, 'adjust_angles_a')

    t = get_tmp()
    base_angle1 = t['angle1']
    best_angle1 = base_angle1
    max_diff = 0
    base_diff = 0

    for delta in [-0.006,-0.003, 0, 0.003,0.006]:
        angle1_test = base_angle1 + delta
        angle0 = 0.0
        angle1 = angle1_test
        angle2 = -angle1_test
        angle3 = 2 * angle1_test

        update_tmp('angle0', angle0)
        update_tmp('angle1', angle1)
        update_tmp('angle2', angle2)
        update_tmp('angle3', angle3)
        ctl.Update_Dac()
        time.sleep(0.4)

        sendc(bob, 'get counts')
        diff = rcv_i(bob)
        if delta == 0:
            base_diff = diff

        if diff > max_diff:
            max_diff = diff
            best_angle1 = angle1_test

    if max_diff - base_diff < ANGLE_COUNT_MARGIN:
        print(f"adjust_angles_a: best {best_angle1:.4f} beats {base_angle1:.4f} "
              f"by only {max_diff - base_diff} counts "
              f"(< {ANGLE_COUNT_MARGIN}); keeping the angle")
        best_angle1 = base_angle1

    angle0 = 0.0
    angle1 = best_angle1
    angle2 = -best_angle1
    angle3 = 2 * best_angle1

    update_tmp('angle0', round(angle0, 3))
    update_tmp('angle1', round(angle1, 3))
    update_tmp('angle2', round(angle2, 3))
    update_tmp('angle3', round(angle3, 3))
    ctl.Update_Dac()

    sendc(bob, 'done')
    sendc(conn, 'adjust_angles_a done')



def adjust_angles_a_qber(conn):
    sendc(bob, 'adjust_angles_a_qber')

    t = get_tmp()
    base_angle1 = t['angle1']

    best_angle1 = base_angle1
    lowest_qber = 1e9

    last_qber = None
    increase_count = 0

    for delta in [-0.006, -0.003, 0, 0.003, 0.006]:
        angle1_test = base_angle1 + delta

        angle0 = 0.0
        angle1 = angle1_test
        angle2 = -angle1_test
        angle3 = 2 * angle1_test

        update_tmp('angle0', angle0)
        update_tmp('angle1', angle1)
        update_tmp('angle2', angle2)
        update_tmp('angle3', angle3)
        ctl.Update_Dac()

        time.sleep(0.4)

        stable_qber = None

        while True:
            time.sleep(0.1)
            qber = ctl.read_qber()

            if qber is None:
                continue

            if stable_qber is None:
                stable_qber = qber
            elif abs(qber - stable_qber) > 1e-6:
                stable_qber = qber
                break

        print(f"ANGLE1 {angle1_test:.4f} → QBER {stable_qber:.6f}")

        if stable_qber < lowest_qber:
            lowest_qber = stable_qber
            best_angle1 = angle1_test

        if last_qber is not None:
            if stable_qber > last_qber:
                increase_count += 1
            else:
                increase_count = 0

        if increase_count >= 2:
            break

        last_qber = stable_qber

    angle0 = 0.0
    angle1 = best_angle1
    angle2 = -best_angle1
    angle3 = 2 * best_angle1

    update_tmp('angle0', round(angle0, 3))
    update_tmp('angle1', round(angle1, 3))
    update_tmp('angle2', round(angle2, 3))
    update_tmp('angle3', round(angle3, 3))
    ctl.Update_Dac()

    sendc(bob, 'done')
    sendc(conn, 'adjust_angles_a_qber done')










def adjust_angles_b(conn):
    sendc(bob, 'adjust_angles_b')
    rcvc(bob)
    sendc(conn, 'adjust_angles_b done')




def adjust_angles_b_qber(conn):
    sendc(bob, 'adjust_angles_b_qber')
    time.sleep(0.1)
    sendc(bob, 'get_angle1')
    base_angle1 = rcv_d(bob)

    best_angle1 = base_angle1
    lowest_qber = 1e9

    last_qber = None
    increase_count = 0

    for delta in [-0.006, -0.003, 0, 0.003, 0.006]:
        angle1_test = base_angle1 + delta

        sendc(bob, 'set_angle1')
        send_d(bob, angle1_test)

        time.sleep(0.5)

        stable_qber = None

        while True:
            time.sleep(0.1)
            qber = ctl.read_qber()

            if qber is None:
                continue

            if stable_qber is None:
                stable_qber = qber
            elif abs(qber - stable_qber) > 1e-6:
                stable_qber = qber
                break

        print(f"ANGLE1 {angle1_test:.4f} → QBER {stable_qber:.6f}")

        if stable_qber < lowest_qber:
            lowest_qber = stable_qber
            best_angle1 = angle1_test

        if last_qber is not None:
            if stable_qber > last_qber:
                increase_count += 1
            else:
                increase_count = 0

        if increase_count >= 2:
            break

        last_qber = stable_qber

    sendc(bob, 'set_angle1')
    send_d(bob, best_angle1)

    sendc(bob, 'done')
    sendc(conn, 'adjust_angles_b_qber done')





def single_peak(conn, sendresult=True):
    t = get_tmp()
    am_mode_init = t['am_mode']
    am2_mode_init = t['am2_mode']

    t['am_mode'] = 'single'
    t['am2_mode'] = 'off'
    save_tmp(t)
    ctl.Update_Dac()

    sendc(bob, 'single_peak')
    rcvc(bob)

    t['am_mode'] = am_mode_init
    t['am2_mode'] = am2_mode_init
    save_tmp(t)
    ctl.Update_Dac()

    if sendresult:
        sendc(conn, 'single_peak done')














def start(conn):
    sendc(bob, 'start')
    t = get_tmp()
    t['pm_mode'] = 'true_rng'
    t['insert_zeros'] = 'on'
    save_tmp(t)
    ctl.Update_Dac()
    rcvc(bob)
    sendc(conn, 'start done')



def set_flag_calibrating():
    with open('/tmp/calibrating.txt', 'w') as f:
        f.write('calibrating')

def clear_flag_calibrating():
    with open('/tmp/calibrating.txt', 'w') as f:
        f.write('not calibrating')

def wait_for_node_idle(timeout=60):
    """Block until gc-alice raises /tmp/node_idle, i.e. the node has answered a
    HwNotReady poll on the control socket with its DMA fds closed and gc itself
    is stopped. Call this right after dropping /tmp/qkd_ready and before
    reconfiguring hardware (init), so calibration never races a mid-session
    node - that race decorrelates the link (QBER ~0.5) until a manual gc+node
    restart. Returns True if the ack arrived, False on timeout."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        if os.path.isfile('/tmp/node_idle'):
            print(colored('node idle ack received (/tmp/node_idle); gc released', 'green', force_color=True))
            return True
        time.sleep(0.5)
    print(colored(f'WARNING: timed out after {timeout}s waiting for /tmp/node_idle; proceeding anyway', 'red', force_color=True))
    return False






# for convencience
# Commands whose reply is a picture followed by a string. The admin client
# reads the picture first, so a failure that skips it leaves the client blocked
# on a length prefix that never arrives -- which is what an unknown command
# used to look like from the outside: a ten minute hang, not an error.
DATA_COMMANDS = ('verify_gates', 'loop_find_gates', 'find_gates',
                 'find_gates_force', 'find_gates_freeze', 'loop_find_gates_new')


functionmap = {}
functionmap['clean'] = clean
functionmap['save'] = save
functionmap['load'] = load
functionmap['init'] = init
functionmap['free_running'] = free_running
functionmap['sync_gc'] = sync_gc
functionmap['compare_gc'] = compare_gc
functionmap['vca_per'] = vca_per
functionmap['laser_on'] = laser_on
functionmap['laser_off'] = laser_off
functionmap['set_laser'] = set_laser
functionmap['qdistance'] = qdistance
functionmap['find_vca'] = find_vca
functionmap['find_am_bias'] = find_am_bias
functionmap['verify_am_bias'] = verify_am_bias
functionmap['loop_find_am_bias'] = loop_find_am_bias
functionmap['loop_find_gates'] = loop_find_gates
functionmap['find_am2_bias'] = find_am2_bias
functionmap['verify_am2_bias'] = verify_am2_bias
functionmap['loop_find_am2_bias'] = loop_find_am2_bias
functionmap['pol_bob'] = pol_bob
functionmap['ad'] = ad
functionmap['scan_gate'] = scan_gate
functionmap['check_gate_edge'] = check_gate_edge
functionmap['find_gates'] = find_gates
functionmap['loop_find_gates_new'] = loop_find_gates_new
functionmap['find_sp'] = find_sp
functionmap['verify_gates'] = verify_gates
functionmap['fs_b'] = fs_b
functionmap['fs_a'] = fs_a
functionmap['fd_b'] = fd_b
functionmap['fd_b_long'] = fd_b_long
functionmap['fd_a'] = fd_a
functionmap['fd_a_long'] = fd_a_long
functionmap['fz_a'] = fz_a
functionmap['fz_b'] = fz_b
functionmap['fz'] = fz
functionmap['set_angles_a'] = set_angles_a
functionmap['adjust_am'] = adjust_am
functionmap['adjust_am_qber'] = adjust_am_qber
functionmap['adjust_angles_a'] = adjust_angles_a
functionmap['adjust_angles_a_qber'] = adjust_angles_a_qber
functionmap['adjust_angles_b'] = adjust_angles_b
functionmap['adjust_angles_b_qber'] = adjust_angles_b_qber
functionmap['adjust_soft_gates'] = adjust_soft_gates
functionmap['set_soft_gates'] = set_soft_gates
functionmap['single_peak'] = single_peak
functionmap['start'] = start



while True:
    conn, addr = server_socket.accept()  # Accept incoming connection from admin
    print(f"Connected by {addr}")
    with open(connection_logfile, 'a') as f:
        f.write(f"{datetime.datetime.now()}\t{addr}\n")

    try:
        while True:
            try:
                # Receive command from client
                command = rcvc(conn)
            except ConnectionResetError:
                print("Client connection was reset. Exiting loop.")
                break

            if command=='':
                break

            set_flag_calibrating()
            print(colored(command+' ...\n', 'blue', force_color=True))

            # Before re-calibrating (init reconfigures gc/FPGA), stop the node and
            # wait for it to release gc: drop the QKD-ready flag (gc-alice answers
            # the node's polls with HwNotReady, the node closes its DMA fds), clear
            # any stale ack, then block until gc-alice re-raises /tmp/node_idle.
            # Doing this BEFORE the init hardware function runs is what prevents the
            # mid-session race that leaves the link decorrelated (QBER ~0.5).
            if command == 'init':
                try:
                    os.remove('/tmp/qkd_ready')
                except FileNotFoundError:
                    pass
                try:
                    os.remove('/tmp/node_idle')   # force a fresh ack from the node
                except FileNotFoundError:
                    pass
                wait_for_node_idle()
                # Short settle between the node-idle ack and the FPGA re-init below:
                # the node releases its DMA fds before raising the flag (close_angles
                # at session stop), and gc-alice releases synchronously on Stop, but
                # gc-bob's release is lazy — it only drops its FPGA fds when its next
                # write to the closed Alice link fails. 2s covers that comfortably.
                print(colored('node idle; waiting 2s for fifos to be released before init', 'yellow', force_color=True))
                time.sleep(2)

            try:
                # Strip the known static prefix rather than splitting on '_' and
                # taking the last token: split('_')[-1] silently grabbed the wrong
                # piece whenever the suffix itself contained an underscore (e.g.
                # a calibration filename like "morning_run" turned save_morning_run
                # into filename "run"). Prefix-stripping is correct for any suffix.
                if command.startswith('find_vca_'):
                    limit = int(command[len('find_vca_'):])
                    print('command: ', command)
                    functionmap['find_vca'](conn, limit)
                elif command.startswith('loop_find_am2_bias_'):
                    x = float(command[len('loop_find_am2_bias_'):])
                    print('command: ', command)
                    functionmap['loop_find_am2_bias'](conn, x)
                elif command.startswith('vca_per_'):
                    per = int(command[len('vca_per_'):])
                    print('command: ', command)
                    functionmap['vca_per'](conn, per)
                elif command.startswith('laser_on_'):
                    nm = int(command[len('laser_on_'):])
                    print('command: ', command)
                    functionmap['laser_on'](conn, nm)
                elif command.startswith('laser_off_'):
                    nm = int(command[len('laser_off_'):])
                    print('command: ', command)
                    functionmap['laser_off'](conn, nm)
                elif command.startswith('set_laser_'):
                    nm = int(command[len('set_laser_'):])
                    print('command: ', command)
                    functionmap['set_laser'](conn, nm)
                elif command.startswith('find_gates'):
                    print('command: ', command)
                    functionmap['find_gates'](conn, force=command.endswith('_force'),
                                              freeze=command.endswith('_freeze'))
                elif command.startswith('save_'):
                    name = command[len('save_'):]
                    functionmap['save'](conn, name)
                elif command.startswith('load_'):
                    name = command[len('load_'):]
                    functionmap['load'](conn, name)
                else:
                    functionmap[command](conn)
            except ConnectionError as e:
                # The persistent Alice<->Bob command socket dropped mid-command
                # (e.g. a WRS link flap). This used to propagate out and kill the
                # whole hws server; instead reconnect to Bob and report the failure
                # to the admin client so the command surfaces as an error.
                print(colored(f'link to Bob lost during {command}: {e}; reconnecting', 'red', force_color=True))
                connect_to_bob(max_tries=30)
                clear_flag_calibrating()
                try:
                    if command in DATA_COMMANDS:
                        send_data(conn, b'')
                    sendc(conn, colored(f'fail: Bob link lost during {command}', 'red', force_color=True))
                except OSError:
                    break
                continue
            except Exception as e:
                # Unknown command, or a function raised: report to the client
                # instead of crashing (previously only the plain-command branch
                # had this guard, so find_vca_/vca_per_/etc. crashed the server).
                print(colored('unkown command or error in function '+command+f': {e}', 'red', force_color=True))
                clear_flag_calibrating()
                try:
                    if command in DATA_COMMANDS:
                        send_data(conn, b'')
                    sendc(conn, colored('fail: unknown command or error in function '+command, 'red', force_color=True))
                except OSError:
                    break
                continue

            print(colored('... '+command+' done \n', 'blue', force_color=True))

            # Arm the QKD-ready flag when calibration finishes (start); gc-alice then
            # answers the node's next poll with HwReady, clears /tmp/node_idle and the
            # node resumes. The init case (drop ready flag + wait for idle) is handled
            # BEFORE dispatch above. /tmp clears on reboot, so a power-cycle leaves the
            # flag down until the next full_init. auto_control's adjust steps touch
            # neither flag, so tuning won't stop a running node.
            if command == 'start':
                open('/tmp/qkd_ready', 'w').close()

            clear_flag_calibrating()


    except KeyboardInterrupt:
        print("Server stopped by keyboard interrupt.")
    finally:
        try:
            conn.shutdown(socket.SHUT_RDWR)  # Properly shutdown connection
        except OSError:
            pass  # Ignore if connection is already closed
        conn.close()

