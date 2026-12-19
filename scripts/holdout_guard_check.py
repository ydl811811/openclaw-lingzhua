import duckdb, os, sys

src = "/vol2/YDL/.openclaw/workspace/astock_export/kline.parquet"
CUT = "2024-12-02"
if not os.path.exists(src):
    print("ALERT kline.parquet 不存在：" + src)
    sys.exit(0)
try:
    c = duckdb.connect()
    mx = c.execute("select max(trade_date), count(*) from read_parquet(?::VARCHAR)", [src]).fetchone()
except Exception as e:
    print("ALERT kline.parquet 读不了：" + repr(e)[:200])
    sys.exit(0)
mx_date, n = str(mx[0]), mx[1]
if mx_date >= CUT:
    print("ALERT holdout 回流：kline.parquet 最大日期 " + mx_date + " >= " + CUT + "，行数 " + str(n))
else:
    print("OK max=" + mx_date + " rows=" + str(n))
