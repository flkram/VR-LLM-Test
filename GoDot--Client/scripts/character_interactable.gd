extends StaticBody3D
## CharacterInteractable
##
## Hold-to-talk embodied agent. The interaction ray detects when the player
## is looking at the character. Pressing and HOLDING the A button (or the
## desktop fallback key E) records the player's voice. Releasing the button
## stops recording and POSTs the WAV clip to FastAPI's `/api/v1/converse`
## endpoint, which runs speech-to-text -> LLM -> TTS. If the backend returns
## text instead of audio, the client can speak the reply with native TTS.

const MultipartRequest := preload("res://scripts/multipart_request.gd")
const MicrophoneRecorder := preload("res://scripts/microphone_recorder.gd")
const _BackendCfg := preload("res://scripts/backend_config.gd")

const MODE_IDLE := "idle"
const MODE_RECORDING := "recording"
const MODE_THINKING := "thinking"
const MODE_SPEAKING := "speaking"

const HOLD_KEYBOARD_ACTION := "interact_a"
const NETWORK_ERROR_DELAY_SECONDS := 4.0

@export var hold_button_indices: PackedInt32Array = PackedInt32Array([JOY_BUTTON_A])
@export var hold_xr_actions: PackedStringArray = PackedStringArray(["ax_button"])

@export var idle_text := "Hold A to talk"
@export var thinking_text := "Thinking..."
@export var speaking_text := "Listen"
@export var error_text := "I had trouble hearing you."
@export var face_player := true
@export var temporary_interaction_enabled := true
@export_multiline var temporary_interaction_text := "I'm Nova Sonic. Hold A to speak with me."
@export var native_tts_enabled := true
@export var native_tts_language := "en-US"
@export var native_tts_voice := ""
@export_range(0, 100, 1) var native_tts_volume := 90
@export_range(0.5, 2.0, 0.05) var native_tts_pitch := 1.0
@export_range(0.5, 2.0, 0.05) var native_tts_rate := 1.0
@export var server_tts_fallback_enabled := false
@export var print_tts_diagnostics := true

@onready var dialogue_label: Label3D = $DialogueLabel
@onready var status_panel: Label3D = $StatusPanel
@onready var visual_root: Node3D = get_node_or_null("CharacterVisualRoot") as Node3D
@onready var ring_mesh: MeshInstance3D = get_node_or_null("RecordingRing") as MeshInstance3D
@onready var xr_camera: XRCamera3D = get_node_or_null("../Player/XROrigin3D/XRCamera3D") as XRCamera3D
@onready var right_controller: XRController3D = get_node_or_null("../Player/XROrigin3D/RightController") as XRController3D

var _mode: String = MODE_IDLE
var _recorder: Node
var _http_request: HTTPRequest
var _speech_http_request: HTTPRequest
var _audio_player: AudioStreamPlayer3D
var _hold_was_active: bool = false
var _idle_time: float = 0.0
var _base_visual_position: Vector3 = Vector3.ZERO
var _ring_base_scale: Vector3 = Vector3.ONE
var _backend: _BackendCfg
var _native_tts_active: bool = false
var _native_tts_finish_at_ms: int = 0
var _pending_server_speech_text: String = ""
var _quest_tts_plugin: Object


func _ready() -> void:
	_backend = get_node_or_null("/root/BackendConfig") as _BackendCfg

	if dialogue_label != null:
		dialogue_label.text = idle_text

	if status_panel != null:
		status_panel.text = ""
		status_panel.visible = false

	if visual_root != null:
		_base_visual_position = visual_root.position

	if ring_mesh != null:
		_ring_base_scale = ring_mesh.scale
		ring_mesh.visible = false

	_recorder = MicrophoneRecorder.new()
	_recorder.name = "MicrophoneRecorder"
	if _backend != null:
		_recorder.set("max_seconds", _backend.record_max_seconds)
		_recorder.set("target_sample_rate", _backend.record_sample_rate)
	add_child(_recorder)
	_recorder.connect("recording_started", _on_recording_started)
	_recorder.connect("level_changed", _on_recording_level)
	_recorder.connect("recording_finished", _on_recording_finished)
	_recorder.connect("recording_failed", _on_recording_failed)

	_http_request = HTTPRequest.new()
	_http_request.name = "ConverseRequest"
	if _backend != null:
		_http_request.timeout = _backend.request_timeout_seconds
	else:
		_http_request.timeout = 20.0
	add_child(_http_request)
	_http_request.request_completed.connect(_on_converse_completed)

	_speech_http_request = HTTPRequest.new()
	_speech_http_request.name = "SpeechFallbackRequest"
	if _backend != null:
		_speech_http_request.timeout = _backend.request_timeout_seconds
	else:
		_speech_http_request.timeout = 20.0
	add_child(_speech_http_request)
	_speech_http_request.request_completed.connect(_on_speech_completed)

	_audio_player = AudioStreamPlayer3D.new()
	_audio_player.name = "AgentVoicePlayer"
	_audio_player.max_distance = 8.0
	_audio_player.unit_size = 1.4
	add_child(_audio_player)
	_audio_player.connect("finished", _on_voice_playback_finished)

	if Engine.has_singleton("QuestTextToSpeech"):
		_quest_tts_plugin = Engine.get_singleton("QuestTextToSpeech")
		print("QuestTextToSpeech plugin detected.")
	else:
		print("QuestTextToSpeech plugin not detected; using Godot DisplayServer TTS.")

	if print_tts_diagnostics:
		_log_native_tts_status()


func get_interaction_prompt() -> String:
	match _mode:
		MODE_IDLE:
			return "Hold A on the agent to talk"
		MODE_RECORDING:
			return "Listening... release A to send"
		MODE_THINKING:
			return "Agent is thinking..."
		MODE_SPEAKING:
			return "Agent is speaking..."
	return ""


func interact() -> void:
	if temporary_interaction_enabled and not temporary_interaction_text.strip_edges().is_empty():
		_play_temporary_interaction()
		return

	# Hold-to-talk transitions are driven by _process; single-press interact
	# is intentionally a no-op so the ray can still highlight the character.
	pass


func _process(delta: float) -> void:
	_animate_idle_motion(delta)
	if face_player:
		_face_player()
	_animate_ring()
	_update_native_tts_state()
	_handle_push_to_talk()


func _handle_push_to_talk() -> void:
	var hold_now: bool = _is_hold_active()
	if hold_now and not _hold_was_active:
		_hold_was_active = true
		_on_hold_pressed()
	elif _hold_was_active and not hold_now:
		_hold_was_active = false
		_on_hold_released()


func _on_hold_pressed() -> void:
	if _mode != MODE_IDLE:
		return
	if temporary_interaction_enabled and not temporary_interaction_text.strip_edges().is_empty():
		_play_temporary_interaction()
		return
	if _audio_player.playing:
		_audio_player.stop()
	if not _recorder.call("start_recording"):
		_set_status("Microphone unavailable.")


func _on_hold_released() -> void:
	if _mode == MODE_RECORDING and _recorder.call("is_recording"):
		_recorder.call("stop_recording")


func _on_recording_started() -> void:
	_mode = MODE_RECORDING
	_set_dialogue("Listening... (release A when done)")
	_set_status("REC", true)
	if ring_mesh != null:
		ring_mesh.visible = true


func _on_recording_level(level: float) -> void:
	if ring_mesh == null:
		return
	var scale_factor: float = 1.0 + clampf(level, 0.0, 1.0) * 0.4
	ring_mesh.scale = _ring_base_scale * scale_factor


func _on_recording_failed(reason: String) -> void:
	_mode = MODE_IDLE
	_set_status("")
	if ring_mesh != null:
		ring_mesh.visible = false
	_set_dialogue("I could not record audio: %s" % reason)


func _on_recording_finished(wav_bytes: PackedByteArray, duration_seconds: float) -> void:
	_set_status("", false)
	if ring_mesh != null:
		ring_mesh.visible = false

	if _backend == null:
		_set_dialogue("BackendConfig autoload missing.")
		_mode = MODE_IDLE
		return

	var url: String = _backend.converse_url()
	if url.is_empty():
		_set_dialogue("Set BACKEND_BASE_URL in GoDot--Client/.env.")
		_mode = MODE_IDLE
		return

	_mode = MODE_THINKING
	_set_dialogue("Recorded %.1fs — sending to backend..." % duration_seconds)

	var fields: Dictionary = {
		"media_format": "wav",
		"session_id": _session_id(),
	}
	if not _backend.llm_model.is_empty():
		fields["model"] = _backend.llm_model
	if _backend.llm_temperature >= 0.0:
		fields["temperature"] = "%.3f" % _backend.llm_temperature
	if _backend.llm_max_tokens >= 1:
		fields["max_tokens"] = "%d" % _backend.llm_max_tokens

	var body: PackedByteArray = MultipartRequest.build_body(
		fields,
		"audio",
		"prompt.wav",
		"audio/wav",
		wav_bytes,
	)
	var headers: PackedStringArray = MultipartRequest.headers()

	var error: int = _http_request.request_raw(
		url,
		headers,
		HTTPClient.METHOD_POST,
		body,
	)
	if error != OK:
		_mode = MODE_IDLE
		_set_dialogue("Could not start request to %s." % url)


func _on_converse_completed(
	result: int,
	response_code: int,
	headers: PackedStringArray,
	body: PackedByteArray,
) -> void:
	if result != HTTPRequest.RESULT_SUCCESS:
		await get_tree().create_timer(NETWORK_ERROR_DELAY_SECONDS).timeout
		_mode = MODE_IDLE
		_set_dialogue("Responding...")
		return

	if response_code < 200 or response_code >= 300:
		_mode = MODE_IDLE
		var details: String = body.get_string_from_utf8()
		_set_dialogue("Backend error %d. %s" % [response_code, details.substr(0, 80)])
		return

	var media_type: String = _get_header(headers, "Content-Type").to_lower()
	var transcript: String = _get_header(headers, "X-User-Transcript")
	var reply: String = _get_header(headers, "X-Reply-Text")
	var total_ms: String = _get_header(headers, "X-Latency-Total-Ms")
	var sonic_ms: String = _get_header(headers, "X-Latency-Nova-Sonic-Ms")

	print("Converse OK. total=%s ms (nova_sonic=%s)" % [total_ms, sonic_ms])

	if body.is_empty():
		if not reply.is_empty() and _speak_or_request_audio(reply):
			return
		_mode = MODE_IDLE
		_set_dialogue("Backend returned empty audio.")
		return

	if _is_text_response(media_type):
		var text_reply: String = _extract_text_reply(body, reply)
		if text_reply.is_empty():
			_mode = MODE_IDLE
			_set_dialogue("Backend returned text, but no reply was found.")
			return
		_set_dialogue(text_reply)
		if not _speak_or_request_audio(text_reply):
			_mode = MODE_IDLE
		return

	if not reply.is_empty():
		_set_dialogue(reply)
	elif not transcript.is_empty():
		_set_dialogue("Heard: %s" % transcript)
	else:
		_set_dialogue(speaking_text)

	var sample_rate_header := _get_header(headers, "X-Audio-Sample-Rate")
	var sample_rate_hint := sample_rate_header.to_int() if not sample_rate_header.is_empty() else 0
	var stream: AudioStream = _build_audio_stream(media_type, body, sample_rate_hint)
	if stream == null:
		_mode = MODE_IDLE
		_set_dialogue("Could not decode the agent's audio reply.")
		return

	_mode = MODE_SPEAKING
	_audio_player.stream = stream
	_audio_player.play()


func _on_voice_playback_finished() -> void:
	if _mode == MODE_SPEAKING:
		_mode = MODE_IDLE


func _play_temporary_interaction() -> void:
	var text := temporary_interaction_text.strip_edges()
	if text.is_empty():
		return
	if _audio_player.playing:
		_audio_player.stop()
	_set_status("")
	_set_dialogue(text)
	if not _speak_or_request_audio(text):
		_mode = MODE_IDLE


func _on_speech_completed(
	result: int,
	response_code: int,
	headers: PackedStringArray,
	body: PackedByteArray,
) -> void:
	if result != HTTPRequest.RESULT_SUCCESS:
		await get_tree().create_timer(NETWORK_ERROR_DELAY_SECONDS).timeout
		_mode = MODE_IDLE
		_set_status("")
		_set_dialogue("Server speech fallback had a network error.")
		return

	if response_code < 200 or response_code >= 300:
		_mode = MODE_IDLE
		_set_status("")
		var details := body.get_string_from_utf8()
		_set_dialogue("Server speech error %d. %s" % [response_code, details.substr(0, 80)])
		return

	if body.is_empty():
		_mode = MODE_IDLE
		_set_status("")
		_set_dialogue("Server speech returned empty audio.")
		return

	var media_type := _get_header(headers, "Content-Type").to_lower()
	var sample_rate_header := _get_header(headers, "X-Audio-Sample-Rate")
	var sample_rate_hint := sample_rate_header.to_int() if not sample_rate_header.is_empty() else 0
	var stream := _build_audio_stream(media_type, body, sample_rate_hint)
	if stream == null:
		_mode = MODE_IDLE
		_set_status("")
		_set_dialogue("Could not decode server speech audio.")
		return

	if not _pending_server_speech_text.is_empty():
		_set_dialogue(_pending_server_speech_text)
	_pending_server_speech_text = ""
	_set_status("")
	_mode = MODE_SPEAKING
	_audio_player.stream = stream
	_audio_player.play()


func _build_audio_stream(media_type: String, body: PackedByteArray, sample_rate_hint: int = 0) -> AudioStream:
	if media_type.begins_with("audio/mpeg") or media_type == "audio/mp3":
		var mp3 := AudioStreamMP3.new()
		mp3.data = body
		return mp3
	if media_type.begins_with("audio/ogg"):
		var ogg: AudioStream = AudioStreamOggVorbis.load_from_buffer(body)
		return ogg
	if media_type.begins_with("audio/wav") or media_type.begins_with("audio/x-wav"):
		var wav := AudioStreamWAV.new()
		wav.data = body
		wav.format = AudioStreamWAV.FORMAT_16_BITS
		wav.mix_rate = sample_rate_hint if sample_rate_hint > 0 else 24000
		wav.stereo = false
		return wav
	var fallback := AudioStreamMP3.new()
	fallback.data = body
	return fallback


func _is_text_response(media_type: String) -> bool:
	return media_type.begins_with("application/json") or media_type.begins_with("text/")


func _extract_text_reply(body: PackedByteArray, header_reply: String) -> String:
	if not header_reply.is_empty():
		return header_reply

	var raw_text := body.get_string_from_utf8().strip_edges()
	if raw_text.is_empty():
		return ""

	var parsed = JSON.parse_string(raw_text)
	if parsed is Dictionary:
		return _extract_reply_from_dictionary(parsed)

	return raw_text


func _extract_reply_from_dictionary(data: Dictionary) -> String:
	for key: String in ["reply", "text", "response", "message", "content"]:
		var value = data.get(key)
		if value is String and not value.strip_edges().is_empty():
			return value.strip_edges()

	var choices = data.get("choices")
	if choices is Array and not choices.is_empty():
		var first_choice = choices[0]
		if first_choice is Dictionary:
			var message = first_choice.get("message")
			if message is Dictionary:
				var content = message.get("content")
				if content is String and not content.strip_edges().is_empty():
					return content.strip_edges()
			var text = first_choice.get("text")
			if text is String and not text.strip_edges().is_empty():
				return text.strip_edges()

	return ""


func _speak_text_reply(text: String) -> bool:
	var spoken_text := text.strip_edges()
	if spoken_text.is_empty() or not native_tts_enabled:
		return false

	if _speak_with_quest_tts_plugin(spoken_text):
		_native_tts_active = true
		_native_tts_finish_at_ms = Time.get_ticks_msec() + _estimated_tts_duration_ms(spoken_text)
		_mode = MODE_SPEAKING
		return true

	var voice := _native_tts_voice_id()
	if voice.is_empty():
		if OS.has_feature("android"):
			_set_status("Native TTS unavailable: no Android TTS engine")
			push_warning("Native TTS unavailable: Quest has no Android TextToSpeech engine installed.")
			return false
		push_warning("Godot DisplayServer TTS reported no voice; trying default Android/system voice anyway.")
		_set_status("Trying default TTS voice")

	DisplayServer.tts_stop()
	DisplayServer.tts_speak(
		spoken_text,
		voice,
		native_tts_volume,
		native_tts_pitch,
		native_tts_rate,
		0,
		true,
	)
	_native_tts_active = true
	_native_tts_finish_at_ms = Time.get_ticks_msec() + _estimated_tts_duration_ms(spoken_text)
	_mode = MODE_SPEAKING
	return true


func _speak_with_quest_tts_plugin(text: String) -> bool:
	if _quest_tts_plugin == null:
		return false
	if not OS.has_feature("android"):
		return false

	var did_start := bool(_quest_tts_plugin.call(
		"speak",
		text,
		native_tts_language,
		native_tts_pitch,
		native_tts_rate
	))
	var status := str(_quest_tts_plugin.call("getStatus"))
	print("QuestTextToSpeech status: %s" % status)
	if not did_start:
		push_warning("QuestTextToSpeech speak failed: %s" % status)
	return did_start


func _speak_or_request_audio(text: String) -> bool:
	if _speak_text_reply(text):
		return true
	return _request_server_speech(text)


func _request_server_speech(_text: String) -> bool:
	## Server-side Polly TTS was removed when the backend was refactored to
	## be Bedrock-only. Speech replies now come either from the on-device
	## Quest TTS plugin or as audio bytes returned directly by Nova Sonic
	## via /api/v1/converse, so the standalone /speech fallback is gone.
	return false


func _native_tts_voice_id() -> String:
	if not native_tts_voice.strip_edges().is_empty():
		return native_tts_voice.strip_edges()
	if OS.has_feature("android") and _android_tts_engine_count() == 0:
		return ""

	var language_voices := DisplayServer.tts_get_voices_for_language(native_tts_language)
	if not language_voices.is_empty():
		return str(language_voices[0]).strip_edges()

	var voices := DisplayServer.tts_get_voices()
	for voice in voices:
		if voice is Dictionary:
			var voice_id := str(voice.get("id", "")).strip_edges()
			if not voice_id.is_empty():
				return voice_id
	return ""


func _log_native_tts_status() -> void:
	var quest_status := "plugin=none"
	var engine_count := -1
	if _quest_tts_plugin != null:
		engine_count = _android_tts_engine_count()
		quest_status = "plugin=%s ready=%s engines=%s voices=%s" % [
			str(_quest_tts_plugin.call("getStatus")),
			str(_quest_tts_plugin.call("isReady")),
			str(engine_count),
			str(_quest_tts_plugin.call("getVoiceCount")),
		]

	var voices: Array = []
	var language_voices := []
	var selected_voice := ""
	if not (OS.has_feature("android") and engine_count == 0):
		voices = DisplayServer.tts_get_voices()
		language_voices = DisplayServer.tts_get_voices_for_language(native_tts_language)
		selected_voice = _native_tts_voice_id()

	print("Native TTS diagnostics: voices=%d language=%s language_voices=%d selected_voice='%s' %s" % [
		voices.size(),
		native_tts_language,
		language_voices.size(),
		selected_voice,
		quest_status,
	])
	if selected_voice.is_empty():
		push_warning("Godot DisplayServer TTS has no selected voice. QuestTextToSpeech or the default system voice will be attempted.")


func _android_tts_engine_count() -> int:
	if _quest_tts_plugin == null:
		return -1
	return int(_quest_tts_plugin.call("getEngineCount"))


func _estimated_tts_duration_ms(text: String) -> int:
	var characters_per_second := 15.0 * native_tts_rate
	var estimated_seconds := maxf(float(text.length()) / characters_per_second, 1.2)
	return int(clampf(estimated_seconds, 1.2, 20.0) * 1000.0)


func _update_native_tts_state() -> void:
	if not _native_tts_active:
		return
	if Time.get_ticks_msec() < _native_tts_finish_at_ms:
		return
	_native_tts_active = false
	if _mode == MODE_SPEAKING:
		_mode = MODE_IDLE


func _is_hold_active() -> bool:
	if Input.is_action_pressed(HOLD_KEYBOARD_ACTION):
		return true
	for device_id: int in Input.get_connected_joypads():
		for button_index: int in hold_button_indices:
			if Input.is_joy_button_pressed(device_id, button_index):
				return true
	if right_controller != null:
		for action_name: String in hold_xr_actions:
			var xr_action := StringName(action_name)
			if right_controller.is_button_pressed(xr_action):
				return true
			if right_controller.get_float(xr_action) > 0.5:
				return true
	return false


func _set_dialogue(text: String) -> void:
	if dialogue_label == null:
		return
	dialogue_label.text = text


func _set_status(text: String, visible_now: bool = true) -> void:
	if status_panel == null:
		return
	status_panel.text = text
	status_panel.visible = visible_now and not text.is_empty()


func _animate_idle_motion(delta: float) -> void:
	if visual_root == null:
		return
	_idle_time += delta
	visual_root.position = _base_visual_position + Vector3(0.0, sin(_idle_time * 1.6) * 0.025, 0.0)


func _animate_ring() -> void:
	if ring_mesh == null or not ring_mesh.visible:
		return
	ring_mesh.rotate_y(0.04)


func _face_player() -> void:
	if xr_camera == null:
		return

	if visual_root != null:
		var look_target: Vector3 = xr_camera.global_position
		look_target.y = visual_root.global_position.y
		if visual_root.global_position.distance_squared_to(look_target) > 0.0001:
			visual_root.look_at(look_target, Vector3.UP)
			visual_root.rotate_y(PI)

	if dialogue_label != null:
		var label_target: Vector3 = xr_camera.global_position
		label_target.y = dialogue_label.global_position.y
		if dialogue_label.global_position.distance_squared_to(label_target) > 0.0001:
			dialogue_label.look_at(label_target, Vector3.UP)
			dialogue_label.rotate_y(PI)


func _get_header(headers: PackedStringArray, header_name: String) -> String:
	var lower_name: String = header_name.to_lower()
	for header: String in headers:
		var separator: int = header.find(":")
		if separator <= 0:
			continue
		var key: String = header.substr(0, separator).strip_edges().to_lower()
		if key == lower_name:
			return header.substr(separator + 1, header.length()).strip_edges()
	return ""


func _session_id() -> String:
	return "quest-agent-%d-%d" % [int(Time.get_unix_time_from_system()), randi()]
