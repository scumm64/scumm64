
import json
with open('data/mi1-ega/rooms/room_051_circus_te/scripts.json') as f:
    d = json.load(f)
d['messages'][81] = 'We' + chr(39) + 'll pay you 478 pieces of eight.'
d['messages'][82] = 'How about 478 pieces of eight?'
with open('data/mi1-ega/rooms/room_051_circus_te/scripts.json','w') as f:
    json.dump(d, f, indent=4)

