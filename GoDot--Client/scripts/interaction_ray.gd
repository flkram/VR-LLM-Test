extends RayCast3D

@export var interaction_action := "interact_a"
@export var interact_distance := 6.0
@export var interaction_button_indices := PackedInt32Array([JOY_BUTTON_A, JOY_BUTTON_B])
@export var interaction_xr_button_actions := PackedStringArray(["ax_button", "by_button"])

@onready var prompt_label: Label3D = $"../PromptLabel"
@onready var right_controller: XRController3D = get_node_or_null("../../RightController") as XRController3D

var interaction_input_was_pressed := false

func _ready() -> void:
	enabled = true
	target_position = Vector3(0.0, 0.0, -interact_distance)
	collide_with_areas = true
	collide_with_bodies = true


func _physics_process(_delta: float) -> void:
	force_raycast_update()
	var interaction_just_pressed := _is_interaction_just_pressed()

	var collider := get_collider()
	var prompt_text := ""

	if collider != null and collider.has_method("interact"):
		prompt_text = "Press A or B to interact"
		if collider.has_method("get_interaction_prompt"):
			prompt_text = str(collider.call("get_interaction_prompt"))

		if interaction_just_pressed:
			collider.call("interact")

	_update_prompt(prompt_text)


func _update_prompt(prompt_text: String) -> void:
	if prompt_label == null:
		return

	prompt_label.visible = not prompt_text.is_empty()
	if prompt_label.visible:
		prompt_label.text = prompt_text


func _is_interaction_just_pressed() -> bool:
	var action_pressed := Input.is_action_just_pressed(interaction_action)
	var button_pressed_now := _is_any_interaction_button_pressed() or _is_any_xr_interaction_button_pressed()
	var button_just_pressed := button_pressed_now and not interaction_input_was_pressed
	interaction_input_was_pressed = button_pressed_now
	return action_pressed or button_just_pressed


func _is_any_interaction_button_pressed() -> bool:
	for device_id in Input.get_connected_joypads():
		for button_index in interaction_button_indices:
			if Input.is_joy_button_pressed(device_id, button_index):
				return true
	return false


func _is_any_xr_interaction_button_pressed() -> bool:
	if _controller_has_interaction_press(right_controller):
		return true

	return false


func _controller_has_interaction_press(controller: XRController3D) -> bool:
	if controller == null:
		return false

	for action_name in interaction_xr_button_actions:
		var xr_action := StringName(action_name)
		if controller.is_button_pressed(xr_action):
			return true
		if controller.get_float(xr_action) > 0.5:
			return true

	return false
