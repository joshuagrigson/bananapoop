import { buildRemoteCandidates, isTeredo, candidateAddress } from '../../src/lib/candidates'

// What the console sends back from /ice: one Teredo candidate plus end marker.
const teredo = '2001:0:4137:9e76:0:f3fd:b6f3:ddc7' // public 73.12.34.56:3074
const offered = [
    { candidate: 'a=candidate:1 1 UDP 2130706431 ' + teredo + ' 3074 typ host ', sdpMid: '0', sdpMLineIndex: 0, messageType: 'iceCandidate' },
    { candidate: 'a=end-of-candidates', sdpMid: '0', sdpMLineIndex: 0 },
]

describe('candidates', () => {
    it('spots Teredo addresses', () => {
        expect(isTeredo(teredo)).toBe(true)
        expect(isTeredo('2001::ce49:7601:e866:efff:62c3:fffe')).toBe(true)
        expect(isTeredo('2600:1700::1')).toBe(false)
        expect(candidateAddress(offered[0].candidate)).toBe(teredo)
    })

    it('puts the LAN route first, then the Teredo-decoded public route, then the original', () => {
        const out = buildRemoteCandidates(offered, { lanAddress: '192.168.254.15' }).map(c => c.candidate.trim())
        expect(out[0]).toBe('a=candidate:20 1 UDP 2130706431 192.168.254.15 9002 typ host')
        expect(out[1]).toBe('a=candidate:21 1 UDP 2130706430 192.168.254.15 3074 typ host')
        expect(out).toContain('a=candidate:22 1 UDP 1 73.12.34.56 9002 typ host')
        expect(out).toContain('a=candidate:23 1 UDP 1 73.12.34.56 3074 typ host')
        expect(out[out.length - 1]).toBe(offered[0].candidate.trim())
        expect(out.some(c => c.includes('end-of-candidates'))).toBe(false)
    })

    it('without a LAN address behaves like Greenlight', () => {
        const out = buildRemoteCandidates(offered).map(c => c.candidate.trim())
        expect(out).toEqual([
            'a=candidate:20 1 UDP 1 73.12.34.56 9002 typ host',
            'a=candidate:21 1 UDP 1 73.12.34.56 3074 typ host',
            offered[0].candidate.trim(),
        ])
    })

    it('can drop the public fallback and keep only the LAN', () => {
        const out = buildRemoteCandidates(offered, { lanAddress: '10.0.0.5', publicFallback: false }).map(c => c.candidate.trim())
        expect(out.filter(c => c.includes('73.12.34.56'))).toHaveLength(0)
        expect(out[0]).toContain('10.0.0.5 9002')
    })

    it('still gives a LAN route when the console sends no candidates', () => {
        const out = buildRemoteCandidates([], { lanAddress: '192.168.254.15' })
        expect(out).toHaveLength(1)
        expect(out[0].candidate).toContain('192.168.254.15 9002')
        expect(out[0].sdpMid).toBe('0')
    })

    it('copes with junk', () => {
        const out = buildRemoteCandidates([{ candidate: 'a=candidate:1 1 UDP 1 2001:zz 1 typ host' } as any, null as any], { lanAddress: '1.2.3.4' })
        expect(out[0].candidate).toContain('1.2.3.4 9002')
    })
})
