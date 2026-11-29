# Synthetic SAME/EAS generator: 520.83 baud AFSK, mark 2083.33 Hz, space 1562.5 Hz, LSB first.
import math, struct, sys
RATE = 48000
BAUD = 520.0 + 5.0/6.0
MARK, SPACE = 2083.0 + 1.0/3.0, 1562.5
out = []
phase = 0.0
def bits(data):
    for b in data:
        for i in range(8):
            yield (b >> i) & 1
def afsk(data):
    global phase
    n = 0.0
    for bit in bits(data):
        f = MARK if bit else SPACE
        n += RATE / BAUD
        while len(out) < round(n_total[0] + n):
            phase += 2 * math.pi * f / RATE
            out.append(0.5 * math.sin(phase))
    n_total[0] += n
n_total = [0.0]
def silence(sec):
    out.extend([0.0] * int(RATE * sec)); n_total[0] = len(out)
def tone(freq, sec, amp=0.3):
    out.extend(amp * math.sin(2*math.pi*freq*i/RATE) for i in range(int(RATE*sec))); n_total[0] = len(out)
hdr = sys.argv[1].encode()
pre = bytes([0xAB] * 16)
silence(1)
for _ in range(3):
    afsk(pre + hdr); silence(1)
tone(1050, 3)            # NWS attention tone
tone(440, 4, 0.2)        # stand-in for voice
for _ in range(3):
    afsk(pre + b"NNNN"); silence(1)
silence(1)
sys.stdout.buffer.write(b"".join(struct.pack("<h", int(max(-1,min(1,s))*32767)) for s in out))
