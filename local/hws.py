#!/bin/python

import socket
import json
import argparse
#from termcolor import colored
import struct
import os


if 'QLINE_CONFIG_DIR' not in os.environ:
    exit("please set QLINE_CONFIG_DIR")

network_file = os.path.join(os.environ['QLINE_CONFIG_DIR'], 'alice/network.json')
ports_for_localhost_file = os.path.join(os.environ['QLINE_CONFIG_DIR'], 'ports_for_localhost.json')

def connect_to_alice(use_localhost=False):
    if use_localhost:
        with open(ports_for_localhost_file, 'r') as f:
            ports_for_localhost = json.load(f)
        host = 'localhost'
        port = ports_for_localhost['hws']
    else:
        with open(network_file, 'r') as f:
            network = json.load(f)
        host = network['ip']['alice']
        port = network['port']['hws']
    
    global alice
    alice = socket.socket()
    alice.connect((host, port))


def recv_exact(l):
    m = bytes(0)
    while len(m)<l:
        chunk = alice.recv(l - len(m))
        if not chunk:                     # server closed/crashed mid-message
            raise ConnectionError("connection to Alice closed (server dropped or crashed)")
        m += chunk
    return m

# send command
def sendc(c):
    b = c.encode()
    m = len(c).to_bytes(1, 'little')+b
    alice.sendall(m)

# receive command
def rcvc():
    b = alice.recv(1)
    if not b:                             # server closed the connection
        raise ConnectionError("connection to Alice closed (server dropped or crashed)")
    l = int.from_bytes(b, 'little')
    mr = recv_exact(l)
    command = mr.decode().strip()
    return command

# send integer
def send_i(value):
    m = struct.pack('i', value)
    alice.sendall(m)

# receive integer
def rcv_i():
    m = recv_exact(4)
    value = struct.unpack('i', m)[0]
    return value

# receive long integer
def rcv_q():
    m = recv_exact(8)
    value = struct.unpack('q', m)[0]
    return value

# send double
def send_d(value):
    m = struct.pack('d', value)
    alice.sendall(m)

# receive double
def rcv_d():
    m = recv_exact(8)
    value = struct.unpack('d', m)[0]
    return value

def rcv_data():
    m = recv_exact(4)
    l = struct.unpack('i', m)[0]
    m = recv_exact(l)
    return m






import argparse

# create top_level parser
parser = argparse.ArgumentParser(
    description="""
Options:
--use_localhost : connect to localhost instead of the IP from network.json (useful for port forwarding)
--full_init_1310 / --full_init_1510 / --full_init_1550
                : reset and calibrate the system for the laser named. An ETS Alice
                  carries 1310 and 1510 with the fiber patched by hand; qline1 has the
                  1550 only. The wavelength has to be stated, there is no bare --full_init.
--command       : execute one or more specific commands
--monitoring    : run the monitoring loop

Available commands for --command:
init                : initialize the FPGA
sync_gc             : synchronize GC
compare_gc          : verify the synchronization
vca_per             : configure VCA percentage
laser_on_<nm>       : switch that laser on (current and limit come from the driver's saved config)
laser_off_<nm>      : switch that laser off, leaving the TEC at setpoint
set_laser_<nm>      : record which laser is patched in; everything wavelength-dependent reads it back
                      (<nm> is 1310, 1510 or 1550 in all three)
qdistance           : measure qdistance, into the key of the patched-in laser
find_vca_nbrcount   : find VCA with a specified number of counts (0–4500 or up to 6000; default: 3000)
find_am_bias        : find AM bias
verify_am_bias      : verify AM bias
loop_find_am_bias   : loop to find AM bias
loop_find_gates     : loop to find gates
find_am2_bias       : find second AM bias
pol_bob             : optimize Bob's polarization controller
ad                  : adjust the gate delay
find_gates          : place both gates from the interferometer geometry. Measures the
                      single-pulse histogram, reads t1 (the ~1 m arm) and t2 (the ~2 m
                      port recombination) off it, and computes qdistance, am_shift, t0,
                      the APD gate width and delay and both soft gates from them. The
                      hardware constants land in Bob's config/system_constants.json.
find_gates_force    : the same, re-measuring everything instead of reusing it -- including a
                      frozen geometry, which is ignored for this run and left stored, so the
                      next plain find_gates goes back to it. To drop a freeze for good use
                      sysconst_tool.py --unfreeze
find_gates_freeze   : run once per laser: measures t1/t2 5 times and freezes the median
                      and its qdistance in Bob's system_constants.json. find_gates (and so
                      full_init) then always uses the frozen values, and fails if the day's
                      read is more than 0.15 ns off them. Run again after moving a fiber.
loop_find_gates_new : find_gates, retried once
check_gate_edge     : check the physical SPD gate is not on a slope/dip, recentre if it is
find_sp             : find single peak
verify_gates        : verify gates
fs_a                : find PM shift for Alice
fs_b                : find PM shift for Bob
fd_a                : find delay for Alice
fd_b                : find delay for Bob
fd_a_long           : find delay long for Alice
fd_b_long           : find delay long for Bob
fz_a                : find zero position for Alice
fz_b                : find zero position for Bob
fz                  : fz_a then fz_b, repeated until neither moves (what full_init runs)
adjust_am           : adjust AM
adjust_soft_gates   : adjust soft gates after calibration
set_soft_gates      : set soft gates during calibration
single_peak         : plot the 'single peak' histogram and generate an image stored in calib_res
start               : start the system
""",
    formatter_class=argparse.RawTextHelpFormatter
)

# add the actual arguments
parser.add_argument("--use_localhost", action="store_true",
                    help="connect to localhost instead of IP from network.json; e.g., for port forwarding")

parser.add_argument("--clean", action="store_true",
                    help="reset config to default")

parser.add_argument("--save", type=str, metavar=("filename"),
                    help="save current settings")

parser.add_argument("--load", type=str, metavar=("filename"),
                    help="load current settings")

parser.add_argument("--first_init", action="store_true",
                    help="long init after deployment")

parser.add_argument("--fast_init", action="store_true",
                    help="use previously saved values to speed up init")

parser.add_argument("--command", type=str, nargs="+",
                    help="execute one or more commands (see description above)")

parser.add_argument("--monitoring", action="store_true",
                    help="run monitoring loop")

parser.add_argument("--auto_control", action="store_true",
                    help="run monitoring loop")

parser.add_argument("--full_init_1310", action="store_true",
                    help="reset and calibrate for the 1310 nm laser")
parser.add_argument("--full_init_1510", action="store_true",
                    help="reset and calibrate for the 1510 nm laser")
parser.add_argument("--full_init_1550", action="store_true",
                    help="reset and calibrate for the 1550 nm laser (qline1)")

# parse arguments
args = parser.parse_args()



connect_to_alice(args.use_localhost)


def interact(command):
    sendc(command)
    if command in ('verify_gates', 'loop_find_gates'):
        pic = rcv_data()
        with open('pics/verify_gates.png', 'wb') as f:
            f.write(pic)
    elif command in ('find_gates', 'find_gates_force', 'find_gates_freeze',
                     'loop_find_gates_new'):
        pic = rcv_data()
        with open('pics/find_gates.png', 'wb') as f:
            f.write(pic)
    try:
        m = rcvc()
    except ConnectionError as e:
        # Previously a dropped/crashed server made rcvc() return '' and this
        # function fall through to a silent exit 0; surface it as a real error.
        print(f"[error] '{command}' failed: {e}")
        exit(1)
    print(m)
    # Case-insensitive: the remote messages are not consistent about it, and
    # "fs_b Fail: pm_shift_Bob is None" slipped past a lowercase test, so
    # full_init carried on through a step that had just refused to produce an
    # angle and still reported 'start done' at the end.
    if 'fail' in m.lower():
        exit(1)


if args.clean:
    interact('clean')

if args.save:
    interact('save_'+args.save)

if args.load:
    interact('load_'+args.load)


def full_init(nm):
    # set_laser first: Update_Dac refuses to run until it knows which laser is
    # patched in, so every step below that touches the modulator depends on it.
    interact(f'set_laser_{nm}')
    interact('init')
    interact(f'laser_on_{nm}')
    interact('sync_gc')
    interact('free_running')
    interact('find_vca')
    interact('loop_find_am_bias')
    interact('loop_find_am2_bias')
#    interact('find_am2_bias')
    interact('pol_bob')
    interact('vca_per_90')
    # Gate placement is computed from the interferometer geometry: find_gates
    # reads t1 and t2 off the single-pulse histogram and derives qdistance,
    # am_shift, t0, the APD gate and both soft gates from them. qdistance comes
    # out of t1 in closed form, so the sweep for it is not needed either.
    #
    # It depends on the am null, and reports how far the gated light stands above
    # the modulator's leakage so a bad null is visible rather than silent. Do not
    # re-run loop_find_am_bias to freshen it first: on system1 it settles on -0.8
    # where a sweep in am_mode off puts the null at -1.0 to -1.1, and at -0.8 the
    # single-pulse histogram is flat and find_gates has nothing to measure.
    # `bias_sweep.py --knob am_bias --am_mode off` is the reliable null.
    interact('find_gates')
    interact('fs_b')
    interact('fs_a')
    interact('fd_b')
    interact('fd_b_long')
    interact('fd_a')
    interact('fd_a_long')
    interact('fz')
    interact('adjust_soft_gates')
    interact('adjust_am')
#    interact('adjust_angles_a')
#    interact('adjust_angles_b')
    interact('start')


for nm in (1310, 1510, 1550):
    if getattr(args, f'full_init_{nm}'):
        full_init(nm)

if args.auto_control:
   # for _ in range(3):
        interact('adjust_soft_gates')
        interact('adjust_am_qber')
#        interact('adjust_angles_a_qber')
#        interact('adjust_angles_b_qber')


elif args.command is not None:
    interact(args.command[0])























