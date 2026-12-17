import xCloudPlayer from '../player'
import { buildRemoteCandidates, CandidateOptions, RemoteCandidate } from './candidates'

export default class Ice {
    private _peerConnection:RTCPeerConnection
    private _iceCandidates: RTCIceCandidate[] = []
    private _options: CandidateOptions = {}

    // What the console offered and what we fed the browser, for diagnosis.
    remoteOffered: RemoteCandidate[] = []
    remoteApplied: RemoteCandidate[] = []

    constructor(player:xCloudPlayer) {
        this._peerConnection = player._peerConnection

        this._peerConnection.addEventListener('icecandidate', event => {
            if(event.candidate) {
                this._iceCandidates.push(event.candidate)
            }
        })
    }

    setOptions(options: CandidateOptions){
        this._options = { ...this._options, ...options }
    }

    getCandidates(){
        return this._iceCandidates
    }

    setRemoteCandidates(candidates:RemoteCandidate[]){
        if(candidates.length === 0){
            console.warn('[ICE] No candidates received from the console')
        }

        this.remoteOffered = candidates
        this.remoteApplied = buildRemoteCandidates(candidates, this._options)
        console.log('[ICE] console offered:', candidates.map(c => c.candidate))
        console.log('[ICE] applying:', this.remoteApplied.map(c => c.candidate))

        for(const c of this.remoteApplied){
            this._peerConnection.addIceCandidate({
                candidate: c.candidate,
                sdpMid: c.sdpMid as string,
                sdpMLineIndex: Number(c.sdpMLineIndex),
            }).catch((error) => {
                console.warn('[ICE] addIceCandidate failed:', c.candidate, error)
            })
        }
    }
}
