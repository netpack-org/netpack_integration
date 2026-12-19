"""
Reads a MySQL dump (mysqldump .sql file) from the old Node.js / Prisma NetPack system
and returns each table's column names and rows. Used by import_mysql_backup.py.

Run on its own to list the tables in a dump:
    python scripts/parse_mysql_dump.py path/to/backup.sql
"""
import re, sys


def parse_values(s, i):
    rows=[]; n=len(s)
    while i<n:
        while i<n and s[i] in ' ,\n': i+=1
        if i>=n or s[i]==';': break
        assert s[i]=='(', s[i:i+50]
        i+=1; row=[]; 
        while True:
            while s[i]==' ': i+=1
            if s[i]=="'":
                i+=1; buf=[]
                while True:
                    c=s[i]
                    if c=='\\':
                        nx=s[i+1]; buf.append({'n':'\n','r':'\r','t':'\t','0':'\0','Z':'\x1a'}.get(nx,nx)); i+=2
                    elif c=="'":
                        if s[i+1]=="'": buf.append("'"); i+=2
                        else: i+=1; break
                    else: buf.append(c); i+=1
                row.append(''.join(buf))
            else:
                m=re.compile(r"[^,)]*").match(s,i); tok=m.group(0).strip(); i=m.end()
                row.append(None if tok=='NULL' else (int(tok) if re.fullmatch(r'-?\d+',tok) else (float(tok) if re.fullmatch(r'-?\d+\.\d*(e[-+]?\d+)?',tok,re.I) else tok)))
            if s[i]==',': i+=1; continue
            if s[i]==')': i+=1; break
        rows.append(row)
    return rows, i
def load(path):
    txt=open(path,encoding='utf-8').read()
    cols={}; data={}
    for m in re.finditer(r"CREATE TABLE `([^`]+)` \((.*?)\n\)", txt, re.S):
        cols[m.group(1)]=re.findall(r"^\s+`([^`]+)`", m.group(2), re.M)
    for m in re.finditer(r"INSERT INTO `([^`]+)` VALUES ", txt):
        rows,_=parse_values(txt, m.end())
        data.setdefault(m.group(1),[]).extend(rows)
    return cols, data
if __name__=='__main__':
    cols,data=load(sys.argv[1])
    for t in cols: print(f"{t:26} rows={len(data.get(t,[])):5}  cols={','.join(cols[t])}"[:400])
