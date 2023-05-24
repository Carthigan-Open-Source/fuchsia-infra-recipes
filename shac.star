# Copyright 2023 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

def recipe_style_guide(ctx):
    """Enforces http://go/fuchsia-recipe-docs#style-guide."""
    for f in ctx.scm.affected_files():
        if not f.endswith(".py"):
            continue
        res = ctx.os.exec(["python3", "scripts/enforce_style_guide.py", f])
        for finding in json.decode(res.stdout):
            ctx.emit.annotation(
                level = "error",
                filepath = f,
                **finding
            )

shac.register_check(recipe_style_guide)
