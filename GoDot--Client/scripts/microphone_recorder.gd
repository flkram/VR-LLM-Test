extends Node
## MicrophoneRecorder
##
## Adds an `AudioStreamMicrophone` input bus, attaches an `AudioEffectCapture`,
## and exposes start/stop methods that the character interactable calls when
## the player presses or releases the push-to-talk button. Captured frames
## are converted to a 16 kHz mono WAV by `WavWriter` so the FastAPI backend
## can hand them straight to AWS Transcribe.
##
## Emits:
##   recording_started
##   level_changed(level: float)             - 0.0 .. 1.0 RMS for UI feedback.
##   recording_finished(wav_bytes: PackedByteArray, duration_seconds: float)
##   recording_failed(reason: String)

const WavWriter := preload("res://scripts/wav_writer.gd")

signal recording_started
signal level_changed(level: float)
signal recording_finished(wav_bytes: PackedByteArray, duration_seconds: float)
signal recording_failed(reason: String)

@export var bus_name := "VRMicrophone"
@export var max_seconds := 12.0
@export var target_sample_rate := 16000  # AWS Transcribe / Nova Sonic want 16 kHz mono.

var _bus_index: int = -1
var _capture_effect: AudioEffectCapture
var _mic_player: AudioStreamPlayer
var _captured_frames: PackedVector2Array = PackedVector2Array()
var _is_recording: bool = false
var _recording_start_time_ms: int = 0
var _input_sample_rate: int = 44100


func _ready() -> void:
	set_process(false)


func is_recording() -> bool:
	return _is_recording


func start_recording() -> bool:
	if _is_recording:
		return true

	if not _ensure_audio_input_enabled():
		recording_failed.emit("Audio input is disabled in project settings.")
		return false

	if not _ensure_capture_pipeline():
		recording_failed.emit("Could not initialize the microphone bus.")
		return false

	# Drain any frames buffered between recordings so we start clean.
	if _capture_effect != null:
		_capture_effect.clear_buffer()

	_captured_frames = PackedVector2Array()
	_is_recording = true
	_recording_start_time_ms = Time.get_ticks_msec()

	if _mic_player != null and not _mic_player.playing:
		_mic_player.play()

	set_process(true)
	recording_started.emit()
	print("MicrophoneRecorder: recording started")
	return true


func stop_recording() -> void:
	if not _is_recording:
		return

	_is_recording = false
	set_process(false)

	# Pull whatever frames are still buffered.
	_drain_capture_buffer()

	if _mic_player != null and _mic_player.playing:
		_mic_player.stop()

	var duration_seconds := float(Time.get_ticks_msec() - _recording_start_time_ms) / 1000.0
	if _captured_frames.is_empty():
		recording_failed.emit("No microphone audio was captured.")
		return

	var capture_rate := _input_sample_rate
	if _capture_effect != null:
		capture_rate = AudioServer.get_mix_rate() as int
	var output_frames := _captured_frames
	var output_rate := capture_rate
	if target_sample_rate > 0 and capture_rate > 0 and capture_rate != target_sample_rate:
		output_frames = _resample_linear(_captured_frames, capture_rate, target_sample_rate)
		output_rate = target_sample_rate
	var wav_bytes := WavWriter.write_pcm16(output_frames, output_rate, true)
	print("MicrophoneRecorder: captured %d frames @ %d Hz, wrote %d frames @ %d Hz (%.2fs, %d bytes)" % [
		_captured_frames.size(),
		capture_rate,
		output_frames.size(),
		output_rate,
		duration_seconds,
		wav_bytes.size(),
	])
	recording_finished.emit(wav_bytes, duration_seconds)
	_captured_frames = PackedVector2Array()


func _process(_delta: float) -> void:
	_drain_capture_buffer()
	_emit_level()
	if (Time.get_ticks_msec() - _recording_start_time_ms) >= int(max_seconds * 1000.0):
		print("MicrophoneRecorder: max duration reached, stopping")
		stop_recording()


func _ensure_audio_input_enabled() -> bool:
	if not ProjectSettings.has_setting("audio/driver/enable_input"):
		ProjectSettings.set_setting("audio/driver/enable_input", true)
	return bool(ProjectSettings.get_setting("audio/driver/enable_input", true))


func _ensure_capture_pipeline() -> bool:
	if _bus_index == -1:
		_bus_index = AudioServer.get_bus_index(bus_name)
		if _bus_index == -1:
			AudioServer.add_bus()
			_bus_index = AudioServer.bus_count - 1
			AudioServer.set_bus_name(_bus_index, bus_name)
			AudioServer.set_bus_send(_bus_index, "Master")
			AudioServer.set_bus_mute(_bus_index, true)
			# Mute the bus locally so the player does not hear themselves.

	if _capture_effect == null:
		var effect := AudioEffectCapture.new()
		AudioServer.add_bus_effect(_bus_index, effect)
		_capture_effect = effect

	if _mic_player == null:
		_mic_player = AudioStreamPlayer.new()
		_mic_player.name = "MicrophoneInput"
		_mic_player.stream = AudioStreamMicrophone.new()
		_mic_player.bus = bus_name
		_mic_player.autoplay = false
		add_child(_mic_player)

	_input_sample_rate = AudioServer.get_mix_rate() as int
	return true


func _drain_capture_buffer() -> void:
	if _capture_effect == null:
		return
	var available := _capture_effect.get_frames_available()
	if available <= 0:
		return
	var frames := _capture_effect.get_buffer(available)
	if frames.is_empty():
		return
	_captured_frames.append_array(frames)


func _resample_linear(frames: PackedVector2Array, src_rate: int, dst_rate: int) -> PackedVector2Array:
	if frames.is_empty() or src_rate == dst_rate:
		return frames
	var src_count := frames.size()
	var dst_count := int(float(src_count) * float(dst_rate) / float(src_rate))
	if dst_count <= 1:
		return frames
	var out := PackedVector2Array()
	out.resize(dst_count)
	var step := float(src_count - 1) / float(dst_count - 1)
	for i in range(dst_count):
		var src_pos := float(i) * step
		var idx := int(src_pos)
		var frac := src_pos - float(idx)
		var a := frames[idx]
		var b := frames[idx + 1] if idx + 1 < src_count else a
		out[i] = a.lerp(b, frac)
	return out


func _emit_level() -> void:
	if _captured_frames.is_empty():
		level_changed.emit(0.0)
		return
	# Compute a quick RMS over the last ~256 frames for UI feedback.
	var window := mini(_captured_frames.size(), 512)
	var sum_squares := 0.0
	for i in range(_captured_frames.size() - window, _captured_frames.size()):
		var frame := _captured_frames[i]
		var sample := (frame.x + frame.y) * 0.5
		sum_squares += sample * sample
	var rms := sqrt(sum_squares / float(window))
	level_changed.emit(clampf(rms * 4.0, 0.0, 1.0))
