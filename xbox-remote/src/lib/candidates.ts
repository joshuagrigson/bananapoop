import Teredo from './teredo'

// Builds the list of remote ICE candidates to give the browser.
//
// The console only offers a Teredo IPv6 candidate (2001:...). The stock
// Windows Xbox app needs a working Windows Teredo adapter to reach it, which
// is the "We found your console but can't connect" failure. We add plain IPv4
// candidates instead, in this order of preference:
//   1. the console's LAN address (no router, no NAT, no Teredo)
//   2. the public IPv4 and port encoded in the Teredo address (Greenlight's trick)
//   3. the console's own candidates, unchanged

export interface RemoteCandidate {
    candidate: string;
    sdpMid?: string | null;
    sdpMLineIndex?: number | string | null;
    messageType?: string;
}

export interface CandidateOptions {
    lanAddress?: string;      // e.g. 192.168.254.15
    lanPorts?: number[];      // extra LAN ports to try; the Teredo port is added too
    publicFallback?: boolean; // keep the Teredo-derived public candidates
}

export const DEFAULT_STREAM_PORT = 9002

export function isTeredo(address: string): boolean {
    return address.toLowerCase().startsWith('2001:0:') || address.toLowerCase().startsWith('2001::')
}

export function candidateAddress(candidate: string): string | undefined {
    const parts = candidate.replace(/^a=/, '').split(' ')
    return parts.length > 4 ? parts[4] : undefined
}

function hostCandidate(foundation: number, priority: number, ip: string, port: number): string {
    return 'a=candidate:' + foundation + ' 1 UDP ' + priority + ' ' + ip + ' ' + port + ' typ host '
}

export function buildRemoteCandidates(remote: RemoteCandidate[], options: CandidateOptions = {}): RemoteCandidate[] {
    const out: RemoteCandidate[] = []
    const seen = new Set<string>()
    const lanPorts = new Set<number>(options.lanPorts && options.lanPorts.length ? options.lanPorts : [DEFAULT_STREAM_PORT])
    const publicFallback = options.publicFallback !== false

    const real = remote.filter((c) => c && c.candidate && c.candidate !== 'a=end-of-candidates')
    const first = real[0] || { sdpMid: '0', sdpMLineIndex: 0 }
    const mid = first.sdpMid === undefined ? '0' : first.sdpMid
    const line = first.sdpMLineIndex === undefined ? 0 : first.sdpMLineIndex

    const push = (candidate: string) => {
        const key = candidate.trim()
        if(seen.has(key)) {return}
        seen.add(key)
        out.push({ candidate, sdpMid: mid, sdpMLineIndex: line })
    }

    const teredos: Teredo[] = []
    for(const c of real){
        const addr = candidateAddress(c.candidate)
        if(addr && isTeredo(addr)){
            try { teredos.push(new Teredo(addr)) } catch(e) { /* malformed: skip */ }
        }
    }
    for(const t of teredos){ lanPorts.add(t.getIpv4Port()) }

    // Higher priority wins the ICE race when several pairs succeed.
    let foundation = 20
    if(options.lanAddress){
        let priority = 2130706431
        for(const port of lanPorts){
            push(hostCandidate(foundation++, priority--, options.lanAddress, port))
        }
    }

    if(publicFallback){
        for(const t of teredos){
            push(hostCandidate(foundation++, 1, t.getIpv4Address(), DEFAULT_STREAM_PORT))
            push(hostCandidate(foundation++, 1, t.getIpv4Address(), t.getIpv4Port()))
        }
    }

    for(const c of real){
        const key = c.candidate.trim()
        if(seen.has(key)) {continue}
        seen.add(key)
        out.push({ candidate: c.candidate, sdpMid: c.sdpMid, sdpMLineIndex: c.sdpMLineIndex })
    }

    return out
}
