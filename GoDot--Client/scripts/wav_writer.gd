extends RefCounted
## WavWriter
##
## Tiny helper that wraps a PackedVector2Array of stereo PCM frames captured
## by an `AudioEffectCapture` into a 16-bit little-endian WAV file. The
## resulting bytes are uploaded to `/api/v1/converse` as the audio payload
## that AWS Transcribe will read.

const RIFF := "RIFF"
const WAVE := "WAVE"
const FMT := "fmt "
const DATA := "data"


static func write_pcm16(stereo_frames: PackedVector2Array, sample_rate: int, mono: bool = true) -> PackedByteArray:
	var channels := 1 if mono else 2
	var bits_per_sample := 16
	var frame_count := stereo_frames.size()
	var data_size := frame_count * channels * bits_per_sample / 8

	var buffer := StreamPeerBuffer.new()
	buffer.big_endian = false

	# RIFF header.
	buffer.put_data(RIFF.to_ascii_buffer())
	buffer.put_u32(36 + data_size)
	buffer.put_data(WAVE.to_ascii_buffer())

	# fmt chunk.
	buffer.put_data(FMT.to_ascii_buffer())
	buffer.put_u32(16)                          # PCM chunk size.
	buffer.put_u16(1)                            # Audio format (PCM = 1).
	buffer.put_u16(channels)
	buffer.put_u32(sample_rate)
	buffer.put_u32(sample_rate * channels * bits_per_sample / 8)  # byte rate
	buffer.put_u16(channels * bits_per_sample / 8)                # block align
	buffer.put_u16(bits_per_sample)

	# data chunk.
	buffer.put_data(DATA.to_ascii_buffer())
	buffer.put_u32(data_size)

	for frame in stereo_frames:
		if mono:
			var sample := clampf((frame.x + frame.y) * 0.5, -1.0, 1.0)
			buffer.put_16(int(sample * 32767.0))
		else:
			buffer.put_16(int(clampf(frame.x, -1.0, 1.0) * 32767.0))
			buffer.put_16(int(clampf(frame.y, -1.0, 1.0) * 32767.0))

	return buffer.data_array
