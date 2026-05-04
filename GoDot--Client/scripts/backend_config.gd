extends Node
## BackendConfig autoload.
##
## Reads `.env` (or any KEY=value file) from the project root at startup so
## the rest of the game can pull the FastAPI base URL and recording knobs
## without hard-coding them into every scene.

const ENV_FILE_PATHS := [
	"res://.env",
	"user://.env",
]

var backend_base_url: String = "http://127.0.0.1:8000"
var request_timeout_seconds: float = 20.0
var record_sample_rate: int = 16000
var record_max_seconds: float = 12.0
var record_media_format: String = "wav"
var llm_model: String = ""
var llm_temperature: float = -1.0
var llm_max_tokens: int = -1


func _ready() -> void:
	var loaded_path := ""
	for path in ENV_FILE_PATHS:
		if _load_file(path):
			loaded_path = path
			break

	if loaded_path.is_empty():
		push_warning("BackendConfig: no .env file found. Using built-in defaults.")
	else:
		print("BackendConfig: loaded settings from %s" % loaded_path)
	print("BackendConfig.backend_base_url=%s" % backend_base_url)


func _load_file(path: String) -> bool:
	if not FileAccess.file_exists(path):
		return false

	var file := FileAccess.open(path, FileAccess.READ)
	if file == null:
		return false

	while not file.eof_reached():
		var line := file.get_line().strip_edges()
		if line.is_empty() or line.begins_with("#"):
			continue
		var separator := line.find("=")
		if separator <= 0:
			continue
		var key := line.substr(0, separator).strip_edges()
		var value := line.substr(separator + 1, line.length()).strip_edges()
		_apply_setting(key, value)

	file.close()
	return true


func _apply_setting(key: String, value: String) -> void:
	match key:
		"BACKEND_BASE_URL":
			if not value.is_empty():
				backend_base_url = value
		"BACKEND_REQUEST_TIMEOUT_SECONDS":
			var parsed_timeout := value.to_float()
			if parsed_timeout > 0.0:
				request_timeout_seconds = parsed_timeout
		"RECORD_SAMPLE_RATE":
			var parsed_rate := value.to_int()
			if parsed_rate > 0:
				record_sample_rate = parsed_rate
		"RECORD_MAX_SECONDS":
			var parsed_seconds := value.to_float()
			if parsed_seconds > 0.0:
				record_max_seconds = parsed_seconds
		"RECORD_MEDIA_FORMAT":
			if not value.is_empty():
				record_media_format = value.to_lower()
		"LLM_MODEL":
			llm_model = value
		"LLM_TEMPERATURE":
			if not value.is_empty():
				llm_temperature = value.to_float()
		"LLM_MAX_TOKENS":
			if not value.is_empty():
				llm_max_tokens = value.to_int()


func chat_url() -> String:
	return _join("/api/v1/chat")


func converse_url() -> String:
	## Audio-in / audio-out via Bedrock Nova Sonic (speech-to-speech).
	return _join("/api/v1/converse")


func _join(suffix: String) -> String:
	var base := backend_base_url.strip_edges().trim_suffix("/")
	if base.is_empty():
		return ""
	return "%s%s" % [base, suffix]
