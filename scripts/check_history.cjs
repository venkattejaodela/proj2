// Run from the repo root with PGlite installed in the local test cache.
const { PGlite } = require("../.pytest_cache/db-test/node_modules/@electric-sql/pglite");
const assert = require("node:assert/strict");
const sql = require("node:fs").readFileSync("supabase/migrations/001_review_history.sql","utf8");
async function main() {
  const db = new PGlite();
  try {
    await db.exec(`create role anon; create role authenticated;
      create schema auth;
      create table auth.users(id uuid primary key);
      create function auth.uid() returns uuid language sql as
        $$ select current_setting('test.owner')::uuid $$;
      grant usage on schema auth to authenticated;`);
    await db.exec(sql);
    await db.exec(sql);
    const one = crypto.randomUUID(), two = crypto.randomUUID();
    await db.exec(`insert into auth.users values ('${one}'), ('${two}');
      set role anon;`);
    await assert.rejects(db.query("select public.check_review_history()"), {code:"42501"});
    await db.exec(`reset role; set role authenticated; set test.owner = '${one}'`);
    assert.deepEqual((await db.query("select public.check_review_history() as ok")).rows, [{ok:true}]);
    assert.equal((await db.query("select * from public.review_history")).rows.length, 0);
    const insert = id => db.query(`insert into public.review_history(id,owner_id,job)
      values ($1,$2,$3)`, [id,one,JSON.stringify({id,status:"complete"})]);
    await insert(crypto.randomUUID());
    assert.equal((await db.query("select * from public.review_history")).rows.length, 1);
    await db.exec(`set test.owner = '${two}'`);
    assert.equal((await db.query("select * from public.review_history")).rows.length, 0);
    await assert.rejects(insert(crypto.randomUUID()), {code:"42501"});
    console.log("Migration, rollback and owner isolation passed");
  } finally {
    await db.close();
  }
}
main().catch(error => { console.error(error.message); process.exitCode = 1; });
