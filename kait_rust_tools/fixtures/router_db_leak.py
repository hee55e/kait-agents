def route_handler(request, db):
    user_id = request.get("user_id")
    rows = db.query("select * from users where id = ?", [user_id])
    return {"rows": rows}
