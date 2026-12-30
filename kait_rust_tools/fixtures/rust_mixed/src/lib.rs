struct Request;

impl Request {
    fn get_user_id(&self) -> usize {
        1
    }
}

struct Db;

impl Db {
    fn query(&self) -> &'static str {
        "ok"
    }
}

pub fn route_handler(request: &Request, db: &Db) -> (&'static str, usize) {
    let user_id = request.get_user_id();
    let row = db.query();
    (row, user_id)
}
