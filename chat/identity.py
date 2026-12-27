import hashlib, re, base64, pathlib
HOLDERS = dict(zip(('HOLDER1','HOLDER2','HOLDER3','HOLDER4','HOLDER5','HOLDER6'), range(1,7)))
ROOMS = ('general','BP','ZF','MG')
def fingerprint(keys, user):
    if user not in HOLDERS: return None
    try:
        p=pathlib.Path(keys)/f'btcz_rescue_k{HOLDERS[user]}.pub'
        parts=p.read_text().split()
        if len(parts)<2 or not parts[0].startswith(('ssh-','ecdsa-','sk-')): return None
        return hashlib.sha256(base64.b64decode(parts[1], validate=True)).hexdigest()
    except (OSError,ValueError): return None
def roles(config):
    result={room:set() for room in ROOMS[1:]}
    try: lines=pathlib.Path(config).read_text().splitlines()
    except OSError: return result
    for line in lines:
        m=re.fullmatch(r'\s*STREAM_(BP|ZF|MG)_KEYHOLDERS\s*=\s*(.*?)\s*',line)
        if m:
            result[m[1]]=set(x.strip().upper() for x in m[2].strip('"\'').split(',')) & HOLDERS.keys()
    return result
