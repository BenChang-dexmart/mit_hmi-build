"""OD tab screenshot for the manual (mock only).
Run from mit_hmi: /usr/bin/python3 docs/manual/shot5.py docs/manual/img"""
import sys

out = sys.argv[1]
src = open("docs/manual/shot.py").read()  # reuse its mock app, pump() and grab(); stop before its own shots
g = {"__name__": "shots"}
exec(compile(src[: src.index('app.geometry("1200x720+40+40")')], "shot_head", "exec"), g)
app, pump, grab = g["app"], g["pump"], g["grab"]

app.geometry("1100x700+40+40")
app.connect()
pump(4)
app.od_var.set(True)
app._od_toggled()
od = app.pages["od"]
pump(1)
od.tree.item("3001", open=True)
od.tree.focus("3001")
od.tree.event_generate("<<TreeviewOpen>>")
pump(3)
od.tree.selection_set("3001:0B")
od.tree.yview_moveto(1.0)
app.update()
od.tree.see("3001")
pump(1)
grab(app, "od")
app._quit()
print("ok")
