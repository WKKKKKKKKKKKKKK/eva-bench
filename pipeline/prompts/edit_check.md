# Task: check that an edited image forms a minimal pair with its base image

Image 1 is the base image. Image 2 was produced by editing image 1.

Intended change: {change}
Must be preserved: {preserve}

Answer:
- change_applied: is the intended change clearly visible in image 2?
- preserved: for each preserved element, is it essentially identical in both images? (small pixel-level differences are fine; a moved camera, different room layout, different person or different lighting are not)
- other_changes: list any other noticeable differences between the images beyond the intended change. Empty list if none.
  Regions that become visible or hidden as a direct consequence of the intended change (e.g. the background or
  machinery revealed where a removed person stood, or what a newly added object covers) are part of the intended
  change, not other changes. So are reflections or screen previews that follow the change naturally.

Return JSON only:
```json
{
  "change_applied": true,
  "preserved": [{"element": "...", "identical": true, "note": ""}],
  "other_changes": [],
  "fix_hint": "if anything failed: one sentence on how the edit prompt should change, else empty"
}
```
