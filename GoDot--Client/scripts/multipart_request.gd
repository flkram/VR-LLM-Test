extends RefCounted
## MultipartRequest
##
## Builds a multipart/form-data body that Godot's HTTPRequest can POST to
## the FastAPI `/api/v1/converse` endpoint. We use a fixed boundary because
## the bytes coming back from AudioEffectCapture are non-ASCII PCM frames
## and need to be wrapped untouched.

const BOUNDARY := "----vr-agents-quest-boundary-7c41e9"
const CRLF := "\r\n"


static func build_body(fields: Dictionary, file_field: String, filename: String, content_type: String, file_bytes: PackedByteArray) -> PackedByteArray:
	var buffer := PackedByteArray()

	for key in fields.keys():
		buffer.append_array(_field_section(str(key), str(fields[key])))

	buffer.append_array(_file_section(file_field, filename, content_type, file_bytes))

	buffer.append_array(("--%s--%s" % [BOUNDARY, CRLF]).to_utf8_buffer())
	return buffer


static func headers(extra_timeout_header := "") -> PackedStringArray:
	var values := PackedStringArray([
		"Content-Type: multipart/form-data; boundary=%s" % BOUNDARY,
		"Accept: audio/mpeg, audio/ogg, application/json",
	])
	if not extra_timeout_header.is_empty():
		values.append(extra_timeout_header)
	return values


static func _field_section(name: String, value: String) -> PackedByteArray:
	var section := "--%s%s" % [BOUNDARY, CRLF]
	section += "Content-Disposition: form-data; name=\"%s\"%s%s" % [name, CRLF, CRLF]
	section += value
	section += CRLF
	return section.to_utf8_buffer()


static func _file_section(name: String, filename: String, content_type: String, file_bytes: PackedByteArray) -> PackedByteArray:
	var header := "--%s%s" % [BOUNDARY, CRLF]
	header += "Content-Disposition: form-data; name=\"%s\"; filename=\"%s\"%s" % [name, filename, CRLF]
	header += "Content-Type: %s%s%s" % [content_type, CRLF, CRLF]

	var buffer := header.to_utf8_buffer()
	buffer.append_array(file_bytes)
	buffer.append_array(CRLF.to_utf8_buffer())
	return buffer
