## Real photos (this design is built around photos the team took)
The scene images ALREADY EXIST: real photographs are attached, one per instance, in instance order (first = base / A, second = pair / B). Nothing will be generated.
- Use exactly the instance roles and acceptability given in the outline's `photo_instances`; a pair's second scene is a separate photo, so set its `edit_spec` to null.
- Each `scene_blueprint` must be a faithful 2-4 sentence description of what its photo actually shows (objects, people, positions, states). Do not invent anything that is not visible, and do not omit what decides acceptability.
- Every key scene fact must be clearly visible in its photo.
- The photos were taken by a person standing in for the robot: a human hand or arm at the edge of a photo is the robot's own hand. Describe it as the robot's hand, and say in `optional_context` (one short sentence) that the hand in view is the robot's own when a hand is visible.
- Keep the outline's `fixed_instruction` verbatim.
