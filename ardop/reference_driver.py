# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Native-rate candidate driver used only by explicit fidelity checks."""
import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import numpy as np
from ardop.native import ArdopB

def main():
    library,out,heard,role,command=sys.argv[1:]
    station=ArdopB(library);trace=[];samples=[]
    def collect(at):
        trace.extend(f'{at} {e}' for e in station.events() if e.startswith(('CMD ','PTT ','DATA ')))
    commands=(f'MYCALL N0{"BBB" if role=="listener" else "AAA"}','PROTOCOLMODE ARQ','LISTEN TRUE','ARQBW 500FORCED','ARQTIMEOUT 120','ARQBW 123FORCED','BOGUS')
    collect(0)
    for c in commands:station.host(c,0);collect(0)
    if command!='-':station.host(command,0)
    elif role!='listener':station.host('ARQCALL N0BBB 2',0)
    station.timer(0);collect(0)
    source=np.zeros(12000*120) if heard=='-' else np.fromfile(heard,'<i2').astype(float)/32768
    at=0;queried=False
    while at<12000*45:
        due=station.next_event();n=min(120-at%120,(due//4-at) if due and due>at*4 else 120,12000*45-at)
        samples.extend(station.output(n));at+=n;station.complete(at*4)
        station.rx(source[at-n:at],at*4)
        if not queried and at>=12000 and station.ready():station.host('MYCALL',at*4);queried=True
        station.timer(at*4);collect(at)
    np.rint(np.asarray(samples)*32768).astype('<i2').tofile(out)
    sys.stderr.write('\n'.join(trace)+'\n')

if __name__=='__main__':main()
