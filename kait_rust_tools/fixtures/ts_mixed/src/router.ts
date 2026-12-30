class Request {
  getUserId(): number {
    return 1;
  }
}

class Db {
  query(): string {
    return "ok";
  }
}

export function routeHandler(request: Request, db: Db): [string, number] {
  const userId = request.getUserId();
  const row = db.query();
  return [row, userId];
}
