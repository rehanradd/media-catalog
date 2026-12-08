package com.raddstream.app.data.probe

/**
 * The playback yield gate (design §5: "never compete with playback").
 *
 * A plain volatile flag, not a flow: the prober reads it between probes
 * on a background thread, and the player writes it from its listener.
 * [com.raddstream.app.player.PlaybackService] sets it — true while the
 * player is playing or buffering, false on idle / ended / service
 * destroy. A probe in flight finishes (it is a few KB and a 10 s cap);
 * the NEXT probe does not start, so a Play tap yields within one probe.
 */
object ProbePlaybackGate {
    @Volatile
    var isPlaybackActive: Boolean = false
}
