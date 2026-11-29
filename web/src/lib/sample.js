/** 示例 diff：取自仓库 tests/fixtures/sample.patch，用于第一次打开时有东西可跑。 */
export const SAMPLE_DIFF = `diff --git a/app/db.py b/app/db.py
index 3f1a2b4..9c8d7e6 100644
--- a/app/db.py
+++ b/app/db.py
@@ -1,3 +1,9 @@
 import sqlite3
-def find_user(uid):
-    return None
+def find_user(uid):
+    conn = sqlite3.connect("app.db")
+    sql = "SELECT * FROM users WHERE id = " + uid
+    return conn.execute(sql)
+
+API_KEY = "sk-live-1234567890abcdef"
+def run(cmd):
+    return eval(cmd)
diff --git a/app/safe.py b/app/safe.py
--- a/app/safe.py
+++ b/app/safe.py
@@ -1,2 +1,2 @@
 def find(conn, uid):
-    return None
+    return conn.execute("SELECT * FROM users WHERE id = ?", (uid,))
`;

export const SAMPLE_TITLE = "feat: 按 uid 查询用户";
