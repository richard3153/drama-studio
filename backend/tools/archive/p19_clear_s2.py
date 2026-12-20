import sqlite3

c = sqlite3.connect("data/drama_studio.sqlite3")
c.execute("update shots set first_frame_path='', qc_status='', qc_note='', qc_json=NULL where id=55")
c.commit()
print("cleared s2")