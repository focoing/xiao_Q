import sqlite3

conn = sqlite3.connect("xiaoq.db")
conn.execute("DELETE FROM messages WHERE session_id = 'mem_test'")
conn.commit()
print("history cleared, memories kept")
