def encode_payload(data):
    return json.dumps(data)


def save_payload(db, payload):
    return db.query(payload)
