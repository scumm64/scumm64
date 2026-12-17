
import json
d = json.load(open('data/mi1-ega/rooms/room_096_firstpart/scripts.json'))
d['fullscreen'] = True
json.dump(d, open('data/mi1-ega/rooms/room_096_firstpart/scripts.json', 'w'), indent=4)

