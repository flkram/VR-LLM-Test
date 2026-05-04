extends CharacterBody3D

@export var move_speed := 2.5
@export var gravity_strength := 9.8
@export var stick_deadzone := 0.2
@export var allow_left_stick_fallback := true
@export var xr_primary_stick_action: StringName = &"primary"
@export var xr_secondary_stick_action: StringName = &"secondary"
@export var xr_retry_duration_seconds := 20.0
@export var xr_retry_interval_seconds := 0.5

@onready var xr_camera: XRCamera3D = $XROrigin3D/XRCamera3D
@onready var left_controller: XRController3D = $XROrigin3D/LeftController
@onready var right_controller: XRController3D = $XROrigin3D/RightController
@onready var fallback_camera: Camera3D = get_node_or_null("DesktopCamera3D") as Camera3D

var xr_retry_elapsed_seconds := 0.0
var xr_retry_cooldown_seconds := 0.0

func _ready() -> void:
	gravity_strength = float(ProjectSettings.get_setting("physics/3d/default_gravity"))
	_ensure_input_bindings()
	_set_xr_active(false)
	call_deferred("_initialize_openxr")


func _process(delta: float) -> void:
	if get_viewport().use_xr:
		return
	if not OS.has_feature("android"):
		return
	if xr_retry_elapsed_seconds >= xr_retry_duration_seconds:
		return

	xr_retry_elapsed_seconds += delta
	xr_retry_cooldown_seconds -= delta
	if xr_retry_cooldown_seconds > 0.0:
		return

	xr_retry_cooldown_seconds = xr_retry_interval_seconds
	_initialize_openxr()


func _physics_process(delta: float) -> void:
	var move_input := _get_move_input()

	var move_direction := _head_relative_direction(move_input)
	velocity.x = move_direction.x * move_speed
	velocity.z = move_direction.z * move_speed

	if not is_on_floor():
		velocity.y -= gravity_strength * delta
	else:
		velocity.y = 0.0

	move_and_slide()


func _head_relative_direction(move_input: Vector2) -> Vector3:
	if move_input.is_zero_approx():
		return Vector3.ZERO

	var head_basis := xr_camera.global_transform.basis

	var right := head_basis.x
	right.y = 0.0
	right = right.normalized()

	var forward := -head_basis.z
	forward.y = 0.0
	forward = forward.normalized()

	return (right * move_input.x + forward * move_input.y).normalized()


func _initialize_openxr() -> void:
	var xr_interface := XRServer.find_interface("OpenXR")
	if xr_interface == null:
		push_warning("OpenXR interface was not found. Launch on a headset runtime for VR mode.")
		_set_xr_active(false)
		return

	if not xr_interface.is_initialized() and not xr_interface.initialize():
		push_warning("OpenXR failed to initialize. Check your headset/runtime setup.")
		_set_xr_active(false)
		return

	_set_xr_active(true)


func _set_xr_active(active: bool) -> void:
	get_viewport().use_xr = active
	if active:
		xr_camera.current = true
		if fallback_camera != null:
			fallback_camera.current = false
	else:
		if fallback_camera != null:
			fallback_camera.current = true


func _get_move_input() -> Vector2:
	var action_input := Vector2(
		Input.get_action_strength("move_right_stick_right") - Input.get_action_strength("move_right_stick_left"),
		Input.get_action_strength("move_right_stick_forward") - Input.get_action_strength("move_right_stick_back")
	)
	var xr_controller_input := _get_best_xr_controller_stick_input()
	var joystick_input := _get_best_quest_stick_input()

	var move_input := action_input
	if xr_controller_input.length() > move_input.length():
		move_input = xr_controller_input
	if joystick_input.length() > move_input.length():
		move_input = joystick_input

	if move_input.length() > 1.0:
		move_input = move_input.normalized()

	return _apply_radial_deadzone(move_input, stick_deadzone)


func _get_best_xr_controller_stick_input() -> Vector2:
	var best_input := _get_xr_controller_stick_input(right_controller)

	if allow_left_stick_fallback:
		var left_input := _get_xr_controller_stick_input(left_controller)
		if left_input.length() > best_input.length():
			best_input = left_input

	if best_input.length() > 1.0:
		best_input = best_input.normalized()

	return best_input


func _get_xr_controller_stick_input(controller: XRController3D) -> Vector2:
	if controller == null:
		return Vector2.ZERO

	var stick_input := controller.get_vector2(xr_primary_stick_action)
	if stick_input.is_zero_approx():
		stick_input = controller.get_vector2(xr_secondary_stick_action)

	# OpenXR thumbstick Y is commonly forward-negative; convert to forward-positive.
	return Vector2(stick_input.x, -stick_input.y)


func _get_best_quest_stick_input() -> Vector2:
	var best_input := Vector2.ZERO
	var best_score := 0.0

	for device_id in Input.get_connected_joypads():
		var device_name := Input.get_joy_name(device_id).to_lower()
		var is_right_controller := device_name.contains("right")
		var is_left_controller := device_name.contains("left")

		var right_stick := Vector2(
			Input.get_joy_axis(device_id, JOY_AXIS_RIGHT_X),
			-Input.get_joy_axis(device_id, JOY_AXIS_RIGHT_Y)
		)
		var right_priority := 2.0 if is_right_controller else 1.0
		var right_score := right_stick.length() * right_priority
		if right_score > best_score:
			best_input = right_stick
			best_score = right_score

		if not allow_left_stick_fallback and not is_right_controller:
			continue

		var left_stick := Vector2(
			Input.get_joy_axis(device_id, JOY_AXIS_LEFT_X),
			-Input.get_joy_axis(device_id, JOY_AXIS_LEFT_Y)
		)
		var left_priority := 0.75
		if is_right_controller:
			# Some XR runtimes expose each hand as a separate joypad,
			# and the right stick arrives as the left axis on the right device.
			left_priority = 2.5
		elif is_left_controller:
			left_priority = 0.5

		var left_score := left_stick.length() * left_priority
		if left_score > best_score:
			best_input = left_stick
			best_score = left_score

	if best_input.length() > 1.0:
		best_input = best_input.normalized()

	return best_input


func _apply_radial_deadzone(input_value: Vector2, deadzone: float) -> Vector2:
	var length := input_value.length()
	if length <= deadzone:
		return Vector2.ZERO
	if deadzone >= 0.999:
		return Vector2.ZERO

	var scaled := (length - deadzone) / (1.0 - deadzone)
	return input_value.normalized() * clampf(scaled, 0.0, 1.0)


func _ensure_input_bindings() -> void:
	_ensure_button_action("interact_a", JOY_BUTTON_A)
	_ensure_button_action("interact_a", JOY_BUTTON_B)
	_ensure_key_action("interact_a", KEY_E)
	_ensure_key_action("interact_a", KEY_ENTER)
	_ensure_axis_action("move_right_stick_left", JOY_AXIS_RIGHT_X, -1.0)
	_ensure_axis_action("move_right_stick_right", JOY_AXIS_RIGHT_X, 1.0)
	_ensure_axis_action("move_right_stick_forward", JOY_AXIS_RIGHT_Y, -1.0)
	_ensure_axis_action("move_right_stick_back", JOY_AXIS_RIGHT_Y, 1.0)
	_ensure_key_action("move_right_stick_forward", KEY_W)
	_ensure_key_action("move_right_stick_back", KEY_S)
	_ensure_key_action("move_right_stick_left", KEY_A)
	_ensure_key_action("move_right_stick_right", KEY_D)


func _ensure_button_action(action_name: String, button_index: JoyButton) -> void:
	if not InputMap.has_action(action_name):
		InputMap.add_action(action_name)

	for event in InputMap.action_get_events(action_name):
		if event is InputEventJoypadButton and event.button_index == button_index:
			return

	var button_event := InputEventJoypadButton.new()
	button_event.button_index = button_index
	InputMap.action_add_event(action_name, button_event)


func _ensure_axis_action(action_name: String, axis_index: JoyAxis, axis_value: float) -> void:
	if not InputMap.has_action(action_name):
		InputMap.add_action(action_name)

	InputMap.action_set_deadzone(action_name, 0.2)

	for event in InputMap.action_get_events(action_name):
		if event is InputEventJoypadMotion and event.axis == axis_index and is_equal_approx(event.axis_value, axis_value):
			return

	var axis_event := InputEventJoypadMotion.new()
	axis_event.axis = axis_index
	axis_event.axis_value = axis_value
	InputMap.action_add_event(action_name, axis_event)


func _ensure_key_action(action_name: String, keycode: Key) -> void:
	if not InputMap.has_action(action_name):
		InputMap.add_action(action_name)

	for event in InputMap.action_get_events(action_name):
		if event is InputEventKey and event.keycode == keycode:
			return

	var key_event := InputEventKey.new()
	key_event.keycode = keycode
	InputMap.action_add_event(action_name, key_event)
