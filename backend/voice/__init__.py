"""Voice transport plane (SRD 1.2): a wrapper around the text core.

Browser mic audio -> WebSocket -> Sarvam Saaras STT (VAD + language detect)
-> ``Agent.next(transcript)`` -> Sarvam Bulbul TTS -> browser playback,
with prebuffer-protected speech onsets and VAD-driven barge-in.

The agent core is consumed strictly through its text interface; running
text-only (CLI / automated evaluation) requires no changes here.
"""
