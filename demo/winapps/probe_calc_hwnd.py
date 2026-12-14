import json
import uiautomation as uia
import win32gui

out = []
def enum(hwnd, _):
    if not win32gui.IsWindowVisible(hwnd):
        return True
    title = win32gui.GetWindowText(hwnd)
    if not title:
        return True
    cls = win32gui.GetClassName(hwnd)
    iconic = win32gui.IsIconic(hwnd)
    rect = win32gui.GetWindowRect(hwnd)
    entry = {"hwnd": hwnd, "title": title, "class": cls, "iconic": iconic, "rect": rect}
    if "alc" in title or "Calculator" in cls or "Calc" in cls:
        # walk UIA children
        try:
            control = uia.ControlFromHandle(hwnd)
            kids = control.GetChildren()
            entry["uia_children"] = len(kids)
            def count(c, depth=0):
                if depth > 6: return 0
                n = 1
                try:
                    for ch in c.GetChildren():
                        n += count(ch, depth + 1)
                except Exception:
                    pass
                return n
            entry["uia_descendants"] = count(control)
            names = [str(k.Name)[:30] for k in kids[:8]]
            entry["child_names"] = names
        except Exception as e:
            entry["uia_error"] = str(e)[:100]
    out.append(entry)
    return True

win32gui.EnumWindows(enum, None)
calc = [e for e in out if "alc" in e.get("title","") or "Calc" in e.get("class","")]
print(json.dumps({"calc_windows": calc, "all_count": len(out)}))
