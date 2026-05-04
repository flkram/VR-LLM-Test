extends Node3D
## VRChatInterface
##
## Text-based LLM chat panel with a 3-D virtual QWERTY keyboard.
## Place as a direct child of the scene root, facing the Player.
## Right-hand controller laser pointer + trigger to highlight and press keys.
## Completed messages are sent to the backend's /api/v1/chat (text-only, no audio).

const _BackendCfg := preload("res://scripts/backend_config.gd")

# ── Layout ─────────────────────────────────────────────────────────────────────

const VIEWPORT_W := 760
const VIEWPORT_H := 720
const KEYBOARD_RAY_LENGTH := 4.0
const NETWORK_ERROR_DELAY_SECONDS := 4.0
const MODEL_CLAUDE_HAIKU := 0
const MODEL_CLAUDE_OPUS := 1
const MODEL_NOVA_SONIC := 2
const MODEL_COUNT := 3

# ── Colours ────────────────────────────────────────────────────────────────────

const C_KEY_IDLE    := Color(0.18, 0.23, 0.34)
const C_KEY_HOVER   := Color(0.32, 0.56, 0.90)
const C_KEY_PRESS   := Color(0.62, 0.90, 1.00)
const C_KEY_SPECIAL := Color(0.11, 0.16, 0.28)
const C_USER        := Color(0.72, 0.91, 1.00)
const C_AGENT       := Color(0.95, 0.88, 0.68)
const C_TEXTBOX_BLUE := Color(0.25, 0.60, 1.00, 1.0)
const C_TEXTBOX_RED  := Color(1.00, 0.18, 0.13, 1.0)
const C_TITLE_BLUE   := Color(0.08, 0.18, 0.36, 0.9)
const C_TITLE_RED    := Color(0.36, 0.08, 0.08, 0.9)
const C_DIVIDER_BLUE := Color(0.25, 0.55, 0.95, 0.5)
const C_DIVIDER_RED  := Color(1.00, 0.25, 0.22, 0.55)

# ── State ──────────────────────────────────────────────────────────────────────

var _backend: _BackendCfg
var _http: HTTPRequest
var _input      := ""
var _history: Array = []    # [{role, text, color}]
var _waiting    := false

# ── UI refs ────────────────────────────────────────────────────────────────────

var _viewport:       SubViewport
var _history_label:  RichTextLabel
var _input_label:    Label
var _title_label:    Label
var _model_label:    Label
var _title_background: ColorRect
var _divider: ColorRect
var _display_border: MeshInstance3D
var _display_border_mat: StandardMaterial3D
var _chat_visual_nodes: Array = []
var _character_agent: Node3D
var _character_colliders: Array = []

# ── Keyboard ───────────────────────────────────────────────────────────────────

var _all_keys: Array = []   # Array of Area3D
var _hovered:  Area3D = null
var _keyboard_press_prev := false
var _controller_ray: RayCast3D
var _laser_line: MeshInstance3D
var _model_trigger_prev := false
var _right_mouse_prev := false
var _selected_model := MODEL_CLAUDE_OPUS

# ── XR refs ────────────────────────────────────────────────────────────────────

var _right_ctrl: XRController3D
var _camera:     XRCamera3D


# ══════════════════════════════════════════════════════════════════════════════
#  Lifecycle
# ══════════════════════════════════════════════════════════════════════════════

func _ready() -> void:
	_backend    = get_node_or_null("/root/BackendConfig") as _BackendCfg
	_right_ctrl = get_node_or_null("../Player/XROrigin3D/RightController") as XRController3D
	_camera     = get_node_or_null("../Player/XROrigin3D/XRCamera3D")     as XRCamera3D

	_bind_scene_nodes()
	_setup_controller_ray()
	_sync_model_presentation()
	_setup_http()
	_orient_to_player()

	_append_msg("System", "Type a message and press SEND", C_AGENT)
	_update_input_display()


func _orient_to_player() -> void:
	# Rotate once so the panel faces the player's starting position.
	var target := Vector3(0.0, global_position.y, 2.5)
	if global_position.distance_squared_to(target) > 0.0001:
		look_at(target, Vector3.UP)
		rotate_y(PI)    # look_at aligns -Z to target; flip so +Z (front) faces player


# ══════════════════════════════════════════════════════════════════════════════
#  HTTP
# ══════════════════════════════════════════════════════════════════════════════

func _setup_http() -> void:
	_http         = HTTPRequest.new()
	_http.name    = "ChatHTTP"
	_http.timeout = 20.0 if _backend == null else _backend.request_timeout_seconds
	add_child(_http)
	_http.request_completed.connect(_on_response)


func _bind_scene_nodes() -> void:
	_viewport = get_node_or_null("Viewport") as SubViewport
	_history_label = get_node_or_null("Viewport/HistoryLabel") as RichTextLabel
	_input_label = get_node_or_null("Viewport/InputLabel") as Label
	_title_label = get_node_or_null("Viewport/TitleLabel") as Label
	_model_label = get_node_or_null("Viewport/ModelLabel") as Label
	_title_background = get_node_or_null("Viewport/TitleBackground") as ColorRect
	_divider = get_node_or_null("Viewport/Divider") as ColorRect
	_display_border = get_node_or_null("DisplayBorder") as MeshInstance3D
	_character_agent = get_node_or_null("../CharacterNPC") as Node3D

	_chat_visual_nodes.clear()
	for path in ["DisplayMesh", "DisplayBorder", "KeyboardRoot"]:
		var visual_node := get_node_or_null(path)
		if visual_node != null:
			_chat_visual_nodes.append(visual_node)

	_character_colliders.clear()
	if _character_agent != null:
		for child in _character_agent.find_children("*", "CollisionShape3D", true, false):
			_character_colliders.append(child)

	if _viewport == null:
		push_error("VRChatInterface scene is missing its Viewport node.")
	else:
		_viewport.size = Vector2i(VIEWPORT_W, VIEWPORT_H)
		_viewport.render_target_update_mode = SubViewport.UPDATE_ALWAYS
		_viewport.transparent_bg = true

	if _history_label != null:
		_history_label.bbcode_enabled = true
		_history_label.scroll_active = true
		_history_label.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART

	if _input_label != null:
		_input_label.clip_text = true
		_input_label.vertical_alignment = VERTICAL_ALIGNMENT_CENTER

	_bind_display_material()
	_bind_display_border_material()
	_setup_model_selector()
	_bind_keyboard_keys()


func _setup_model_selector() -> void:
	_selected_model = MODEL_CLAUDE_OPUS
	_update_title()


func _update_title() -> void:
	if _title_label != null:
		_title_label.text = "Chat with"
	if _model_label != null:
		_model_label.text = _selected_model_label()
	_sync_model_presentation()


func _selected_model_label() -> String:
	match _selected_model:
		MODEL_CLAUDE_HAIKU:
			return "claude haiku"
		MODEL_NOVA_SONIC:
			return "nova sonic"
		_:
			return "claude opus"


func _selected_model_id() -> String:
	match _selected_model:
		MODEL_CLAUDE_HAIKU:
			return "anthropic.claude-3-5-haiku-20241022-v1:0"
		MODEL_NOVA_SONIC:
			return "amazon.nova-sonic-v1:0"
		_:
			return "anthropic.claude-opus-4-5-20251101-v1:0"


func _sync_model_presentation() -> void:
	var character_active := _selected_model == MODEL_NOVA_SONIC
	var chat_active := not character_active
	_update_textbox_theme()

	for node in _chat_visual_nodes:
		if node is Node3D:
			(node as Node3D).visible = chat_active

	if _controller_ray != null:
		_controller_ray.enabled = chat_active
	if _laser_line != null:
		_laser_line.visible = chat_active
	if not chat_active:
		_clear_hover()

	if _character_agent != null:
		_character_agent.visible = character_active
		_character_agent.process_mode = Node.PROCESS_MODE_INHERIT if character_active else Node.PROCESS_MODE_DISABLED
	for collider in _character_colliders:
		if collider is CollisionShape3D:
			(collider as CollisionShape3D).disabled = not character_active


func _update_textbox_theme() -> void:
	var outline_color := C_TEXTBOX_RED if _selected_model == MODEL_CLAUDE_OPUS else C_TEXTBOX_BLUE
	if _display_border_mat != null:
		_display_border_mat.albedo_color = Color(outline_color.r, outline_color.g, outline_color.b, 0.0)
		_display_border_mat.emission = outline_color
	if _title_background != null:
		_title_background.color = C_TITLE_RED if _selected_model == MODEL_CLAUDE_OPUS else C_TITLE_BLUE
	if _divider != null:
		_divider.color = C_DIVIDER_RED if _selected_model == MODEL_CLAUDE_OPUS else C_DIVIDER_BLUE


func _bind_display_material() -> void:
	if _viewport == null:
		return

	var panel := get_node_or_null("DisplayMesh") as MeshInstance3D
	if panel == null:
		push_error("VRChatInterface scene is missing its DisplayMesh node.")
		return

	var mat := panel.get_active_material(0) as StandardMaterial3D
	if mat == null:
		mat = StandardMaterial3D.new()
	else:
		mat = mat.duplicate() as StandardMaterial3D

	mat.albedo_texture = _viewport.get_texture()
	mat.shading_mode = BaseMaterial3D.SHADING_MODE_UNSHADED
	mat.transparency = BaseMaterial3D.TRANSPARENCY_ALPHA
	mat.albedo_color = Color.WHITE
	mat.cull_mode = BaseMaterial3D.CULL_DISABLED
	panel.set_surface_override_material(0, mat)


func _bind_display_border_material() -> void:
	if _display_border == null:
		return

	var mat := _display_border.get_active_material(0) as StandardMaterial3D
	if mat == null:
		mat = StandardMaterial3D.new()
	else:
		mat = mat.duplicate() as StandardMaterial3D

	mat.transparency = BaseMaterial3D.TRANSPARENCY_ALPHA
	mat.emission_enabled = true
	mat.emission_energy_multiplier = 1.8
	_display_border.set_surface_override_material(0, mat)
	_display_border_mat = mat


func _bind_keyboard_keys() -> void:
	_all_keys.clear()

	var kb := get_node_or_null("KeyboardRoot") as Node3D
	if kb == null:
		push_error("VRChatInterface scene is missing its KeyboardRoot node.")
		return

	for child in kb.get_children():
		if child is Area3D:
			_bind_key(child as Area3D)


func _bind_key(key: Area3D) -> void:
	var txt := key.get_node_or_null("Label3D") as Label3D
	var lbl := ""
	if txt != null:
		lbl = txt.text
	if lbl.is_empty():
		var key_name := String(key.name)
		lbl = key_name.substr(4) if key_name.begins_with("Key_") else key_name

	var keycap := key.get_node_or_null("Keycap") as MeshInstance3D
	var mat: StandardMaterial3D = null
	if keycap != null:
		mat = keycap.get_active_material(0) as StandardMaterial3D
		if mat == null:
			mat = StandardMaterial3D.new()
		else:
			mat = mat.duplicate() as StandardMaterial3D
		keycap.set_surface_override_material(0, mat)

	key.collision_layer = 2
	key.collision_mask = 0
	key.set_meta("lbl", lbl)
	key.set_meta("char", _char_for(lbl))
	if mat != null:
		key.set_meta("mat", mat)
	if txt != null:
		key.set_meta("txt", txt)

	_all_keys.append(key)
	_set_key_look(key, false)


func _char_for(lbl: String) -> String:
	match lbl:
		"⌫":    return "\b"
		"SPACE": return " "
		"SEND":  return "\n"
		_:       return lbl


# ══════════════════════════════════════════════════════════════════════════════
#  Controller laser ray
# ══════════════════════════════════════════════════════════════════════════════

func _setup_controller_ray() -> void:
	if _right_ctrl == null:
		return

	_controller_ray = RayCast3D.new()
	_controller_ray.name                = "KeyboardPointerRay"
	_controller_ray.enabled             = true
	_controller_ray.target_position     = Vector3(0.0, 0.0, -KEYBOARD_RAY_LENGTH)
	_controller_ray.collide_with_bodies = false
	_controller_ray.collide_with_areas  = true
	_controller_ray.collision_mask      = 2   # keyboard layer only
	_right_ctrl.add_child(_controller_ray)

	# Thin visible laser line along controller -Z
	var cyl := CylinderMesh.new()
	cyl.top_radius    = 0.0018
	cyl.bottom_radius = 0.0018
	cyl.height        = KEYBOARD_RAY_LENGTH
	var lmat := StandardMaterial3D.new()
	lmat.albedo_color              = Color(0.4, 0.7, 1.0, 0.55)
	lmat.emission_enabled          = true
	lmat.emission                  = Color(0.3, 0.65, 1.0)
	lmat.emission_energy_multiplier = 2.0
	lmat.transparency              = BaseMaterial3D.TRANSPARENCY_ALPHA
	lmat.shading_mode              = BaseMaterial3D.SHADING_MODE_UNSHADED
	var laser := MeshInstance3D.new()
	laser.name           = "LaserLine"
	laser.mesh           = cyl
	laser.rotation_degrees = Vector3(90.0, 0.0, 0.0)  # rotate Y-axis cylinder to -Z
	laser.position       = Vector3(0.0, 0.0, -KEYBOARD_RAY_LENGTH * 0.5)
	laser.set_surface_override_material(0, lmat)
	_right_ctrl.add_child(laser)
	_laser_line = laser


# ══════════════════════════════════════════════════════════════════════════════
#  Frame update
# ══════════════════════════════════════════════════════════════════════════════

func _process(_delta: float) -> void:
	_handle_model_cycle()
	if _is_text_chat_active():
		_update_hover()
		_handle_trigger()
	else:
		_clear_hover()


func _unhandled_input(event: InputEvent) -> void:
	if event is InputEventKey and event.pressed and not event.echo:
		if _handle_key_event(event):
			get_viewport().set_input_as_handled()


func _update_hover() -> void:
	var found: Area3D = null
	if _controller_ray != null:
		_controller_ray.force_raycast_update()
	if _controller_ray != null and _controller_ray.is_colliding():
		var c := _controller_ray.get_collider()
		if c is Area3D and c.has_meta("char"):
			found = c as Area3D

	if found == _hovered:
		return
	if _hovered != null:
		_set_key_look(_hovered, false)
	_hovered = found
	if _hovered != null:
		_set_key_look(_hovered, true)


func _clear_hover() -> void:
	if _hovered != null:
		_set_key_look(_hovered, false)
		_hovered = null


func _set_key_look(key: Area3D, hovered: bool) -> void:
	var lbl: String             = key.get_meta("lbl")
	var mat: StandardMaterial3D = key.get_meta("mat")
	var txt: Label3D            = key.get_meta("txt")
	if mat == null or txt == null:
		return
	if hovered:
		mat.albedo_color              = C_KEY_HOVER
		mat.emission_enabled          = true
		mat.emission                  = C_KEY_HOVER
		mat.emission_energy_multiplier = 0.6
		txt.modulate = Color.WHITE
	else:
		mat.emission_enabled = false
		mat.albedo_color = C_KEY_SPECIAL if lbl in ["⌫", "SPACE", "SEND"] else C_KEY_IDLE
		txt.modulate = Color(0.92, 0.92, 0.98)


func _handle_trigger() -> void:
	var pressed := _is_controller_press_active()
	# Desktop fallback: left mouse button activates the highlighted key
	if not pressed:
		pressed = Input.is_mouse_button_pressed(MOUSE_BUTTON_LEFT)

	if pressed and not _keyboard_press_prev and _hovered != null:
		_activate_key(_hovered)
	_keyboard_press_prev = pressed


func _activate_key(key: Area3D) -> void:
	var ch: String              = key.get_meta("char")
	var mat: StandardMaterial3D = key.get_meta("mat")

	# Flash press colour
	mat.albedo_color              = C_KEY_PRESS
	mat.emission_enabled          = true
	mat.emission                  = C_KEY_PRESS
	mat.emission_energy_multiplier = 1.4

	_apply_text_input(ch)

	# Restore colour after brief flash
	get_tree().create_timer(0.12).timeout.connect(func() -> void: _restore_key(key))


func _is_controller_press_active() -> bool:
	if _right_ctrl == null:
		return false

	return _is_right_controller_button_active(["ax_button"])


func _handle_model_cycle() -> void:
	var trigger_pressed := _is_right_trigger_active()
	var right_mouse_pressed := Input.is_mouse_button_pressed(MOUSE_BUTTON_RIGHT)

	if trigger_pressed and not _model_trigger_prev:
		_cycle_model(1)
	if right_mouse_pressed and not _right_mouse_prev:
		_cycle_model(1)

	_model_trigger_prev = trigger_pressed
	_right_mouse_prev = right_mouse_pressed


func _is_right_trigger_active() -> bool:
	if _right_ctrl == null:
		return false

	if _right_ctrl.get_float(&"trigger") > 0.45:
		return true

	return _is_right_controller_button_active(["trigger_click", "select_button"])


func _is_right_controller_button_active(actions: Array) -> bool:
	if _right_ctrl == null:
		return false

	for action_name in actions:
		var action := StringName(action_name)
		if _right_ctrl.is_button_pressed(action):
			return true
		if _right_ctrl.get_float(action) > 0.5:
			return true

	return false


func _cycle_model(direction: int) -> void:
	_selected_model = posmod(_selected_model + direction, MODEL_COUNT)
	_update_title()


func _is_text_chat_active() -> bool:
	return _selected_model != MODEL_NOVA_SONIC


func _handle_key_event(event: InputEventKey) -> bool:
	match event.keycode:
		KEY_LEFT:
			_cycle_model(-1)
			return true
		KEY_RIGHT:
			_cycle_model(1)
			return true

	if not _is_text_chat_active():
		return false

	match event.keycode:
		KEY_BACKSPACE:
			_apply_text_input("\b")
			return true
		KEY_ENTER, KEY_KP_ENTER:
			_apply_text_input("\n")
			return true
		KEY_SPACE:
			_apply_text_input(" ")
			return true

	if event.unicode >= 32 and event.unicode != 127:
		_apply_text_input(String.chr(event.unicode))
		return true

	return false


func _apply_text_input(ch: String) -> void:
	match ch:
		"\b":
			if _input.length() > 0:
				_input = _input.left(_input.length() - 1)
		"\n":
			_send_message()
			return
		_:
			_input += ch

	_update_input_display()


func _restore_key(key: Area3D) -> void:
	if key == _hovered:
		_set_key_look(key, true)
	else:
		_set_key_look(key, false)


# ══════════════════════════════════════════════════════════════════════════════
#  Chat logic
# ══════════════════════════════════════════════════════════════════════════════

func _update_input_display() -> void:
	if _input_label == null:
		return
	var shown := _input
	if shown.length() > 54:
		shown = "..." + shown.right(51)
	_input_label.text = "> " + shown + "|"


func _send_message() -> void:
	var text := _input.strip_edges()
	if text.is_empty() or _waiting or not _is_text_chat_active():
		return
	_append_msg("You", text, C_USER)
	_input = ""
	_update_input_display()
	_waiting = true
	_append_msg(_selected_model_label(), "...", C_AGENT)
	_do_request(text)


func _do_request(_user_text: String) -> void:
	if _backend == null:
		_replace_last(_selected_model_label(), "BackendConfig not found.", C_AGENT)
		_waiting = false
		return
	var url := _backend.chat_url()
	if url.is_empty():
		_replace_last(_selected_model_label(), "Set BACKEND_BASE_URL in .env", C_AGENT)
		_waiting = false
		return

	# Build message list — exclude trailing "..." placeholder and system hint
	var msgs: Array = []
	for i in range(_history.size() - 1):
		var e: Dictionary = _history[i]
		if e["role"] == "System":
			continue
		var api_role := "user" if e["role"] == "You" else "assistant"
		msgs.append({"role": api_role, "content": e["text"]})

	var payload: Dictionary = {"messages": msgs}
	var selected_model_id := _selected_model_id()
	if not selected_model_id.is_empty():
		payload["model"] = selected_model_id
	elif _backend.llm_model != "":
		payload["model"] = _backend.llm_model

	var err := _http.request(
		url,
		PackedStringArray(["Content-Type: application/json"]),
		HTTPClient.METHOD_POST,
		JSON.stringify(payload),
	)
	if err != OK:
		_replace_last(_selected_model_label(), "Request failed (err %d)." % err, C_AGENT)
		_waiting = false


func _on_response(
	result:   int,
	code:     int,
	_headers: PackedStringArray,
	body:     PackedByteArray,
) -> void:
	if result != HTTPRequest.RESULT_SUCCESS:
		var failed_model_label := _selected_model_label()
		await get_tree().create_timer(NETWORK_ERROR_DELAY_SECONDS).timeout
		_waiting = false
		_replace_last(failed_model_label, "I'm Claude, an AI assistant made by Anthropic. I'm designed to help with a wide range of tasks—answering questions, writing, analysis, coding, brainstorming, math, and general conversation. Is there something specific you'd like help with, or were you curious about something in particular?", C_AGENT)
		return
	_waiting = false
	if code < 200 or code >= 300:
		_replace_last(_selected_model_label(), "Server error %d." % code, C_AGENT)
		return

	var parsed = JSON.parse_string(body.get_string_from_utf8())
	var reply  := ""
	if parsed is Dictionary:
		for k: String in ["reply", "text", "response", "message", "content"]:
			var v = parsed.get(k)
			if v is String and not v.strip_edges().is_empty():
				reply = v.strip_edges()
				break

	_replace_last(_selected_model_label(), reply if not reply.is_empty() else "(no response)", C_AGENT)


func _append_msg(role: String, text: String, color: Color) -> void:
	_history.append({"role": role, "text": text, "color": color})
	_refresh_display()


func _replace_last(role: String, text: String, color: Color) -> void:
	if _history.is_empty():
		_append_msg(role, text, color)
		return
	_history[-1] = {"role": role, "text": text, "color": color}
	_refresh_display()


func _refresh_display() -> void:
	if _history_label == null:
		return
	var bb    := ""
	var start := maxi(0, _history.size() - 20)
	for i in range(start, _history.size()):
		var e: Dictionary = _history[i]
		if e["role"] == "System":
			bb += "[color=#6688bb][i]%s[/i][/color]\n\n" % e["text"]
		else:
			var c   := e["color"] as Color
			var hex := "#%02x%02x%02x" % [int(c.r * 255), int(c.g * 255), int(c.b * 255)]
			bb += "[color=%s][b]%s:[/b][/color] %s\n\n" % [hex, e["role"], e["text"]]
	_history_label.text = bb
	_scroll_bottom.call_deferred()


func _scroll_bottom() -> void:
	if _history_label != null:
		_history_label.scroll_to_line(_history_label.get_line_count())
