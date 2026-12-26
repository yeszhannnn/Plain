/* WebSocket rooms: what one page sends, the other pages in the room hear. One thread serves every socket, so a slow page
   holds no other up and no rule waits for a page. Everything here is under ws_mu; nothing here waits while it holds it. */
enum { WS_PAYLOAD=16384, WS_WAITING=262144, WS_ROOM=192, WS_BURST=64 };
typedef struct {
    pl_socket fd;
    SSL *ssl;
    long long visitor;
    char room[WS_ROOM],*email;              /* email and who: the account it was opened with, in an app with accounts */
    uint64_t who;
    int closing,said,gone,burst,asked;
    size_t in_n,part_n,out_n,out_sent,out_room;
    int in_parts;
    double heard,began,burst_at,moved;
    unsigned char *in,*part,*out;           /* what arrived, the pieces of one message so far, what waits to be sent */
} WsPeer;
static WsPeer **ws_peers;
static int ws_count,ws_room,ws_stopping,ws_running;
static pthread_mutex_t ws_mu=PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t ws_empty=PTHREAD_COND_INITIALIZER;

static uint32_t ws_rol(uint32_t x,unsigned n){return (x<<n)|(x>>(32-n));}
static const char ws_b64[]="ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
static int ws_key(const char *key){
    if(strlen(key)!=24||key[22]!='='||key[23]!='=')return 0;
    for(unsigned i=0;i<22;i++)if(!strchr(ws_b64,key[i]))return 0;
    return ((strchr(ws_b64,key[21])-ws_b64)&15)==0;
}
/* RFC 6455 SHA-1 framing; session authentication independently uses HMAC. */
static void ws_accept_key(char out[29],const char *key){
    unsigned char chunk[128]={0},digest[20];
    memcpy(chunk,key,24);memcpy(chunk+24,"258EAFA5-E914-47DA-95CA-C5AB0DC85B11",36);
    chunk[60]=0x80;chunk[126]=1;chunk[127]=0xe0;
    uint32_t h[5]={0x67452301,0xefcdab89,0x98badcfe,0x10325476,0xc3d2e1f0};
    for(unsigned block=0;block<2;block++){
        uint32_t w[80];
        for(unsigned i=0;i<16;i++){
            unsigned k=64*block+4*i;
            w[i]=((uint32_t)chunk[k]<<24)|((uint32_t)chunk[k+1]<<16)|((uint32_t)chunk[k+2]<<8)|chunk[k+3];
        }
        for(unsigned i=16;i<80;i++)w[i]=ws_rol(w[i-3]^w[i-8]^w[i-14]^w[i-16],1);
        uint32_t a=h[0],b=h[1],c=h[2],d=h[3],e=h[4];
        for(unsigned i=0;i<80;i++){
            uint32_t f,k;
            if(i<20){f=(b&c)|(~b&d);k=0x5a827999;}
            else if(i<40){f=b^c^d;k=0x6ed9eba1;}
            else if(i<60){f=(b&c)|(b&d)|(c&d);k=0x8f1bbcdc;}
            else{f=b^c^d;k=0xca62c1d6;}
            uint32_t t=ws_rol(a,5)+f+e+k+w[i];
            e=d;d=c;c=ws_rol(b,30);b=a;a=t;
        }
        h[0]+=a;h[1]+=b;h[2]+=c;h[3]+=d;h[4]+=e;
    }
    for(unsigned i=0;i<20;i++)digest[i]=(unsigned char)(h[i/4]>>(24-8*(i%4)));
    unsigned p=0;
    for(unsigned i=0;i<20;i+=3){
        unsigned a=digest[i],b=i+1<20?digest[i+1]:0,c=i+2<20?digest[i+2]:0;
        out[p++]=ws_b64[a>>2];out[p++]=ws_b64[((a&3)<<4)|(b>>4)];
        out[p++]=i+1<20?ws_b64[((b&15)<<2)|(c>>6)]:'=';
        out[p++]=i+2<20?ws_b64[c&63]:'=';
    }
    out[p]=0;
}
static int ws_token(const char *header,const char *word){
    while(*header){
        header+=strspn(header," \t,");
        size_t n=strcspn(header,","),k=n;
        while(k&&(header[k-1]==' '||header[k-1]=='\t'))k--;
        if(k==strlen(word)&&!strncasecmp(header,word,k))return 1;
        header+=n;
    }
    return 0;
}
static int ws_utf8(const unsigned char *p,size_t len){
    size_t i=0;
    while(i<len){
        unsigned c=p[i++],n,cp,min;
        if(c<0x80)continue;
        if(c>=0xc2&&c<=0xdf){n=1;cp=c&31;min=0x80;}
        else if(c>=0xe0&&c<=0xef){n=2;cp=c&15;min=0x800;}
        else if(c>=0xf0&&c<=0xf4){n=3;cp=c&7;min=0x10000;}
        else return 0;
        if(len-i<n)return 0;
        while(n--){c=p[i++];if((c&0xc0)!=0x80)return 0;cp=(cp<<6)|(c&63);}
        if(cp<min||cp>0x10ffff||(cp>=0xd800&&cp<=0xdfff))return 0;
    }
    return 1;
}
static void ws_wake(void){ if(ws_running)pl_wake(); }
static void ws_cut(WsPeer *c,int code){ if(!c->closing)c->closing=code; }
/* a new visit: the pages of the old one hear nothing more */
static void ws_revoke(long long visitor){
    pthread_mutex_lock(&ws_mu);
    for(int i=0;i<ws_count;i++)if(ws_peers[i]->visitor==visitor)ws_cut(ws_peers[i],1008);
    ws_wake();
    pthread_mutex_unlock(&ws_mu);
}
/* The account with this email in the accounts as JSON, as one number: 0 when there is none, another when it changed. */
static uint64_t ws_account(const char *accounts,const char *email){
    Buf want={0};
    buf_puts(&want,"\"email\": ");json_text(&want,email);
    int depth=0,text=0,found=0;
    uint64_t hash=0;
    for(const char *p=accounts;*p;p++){
        if(!text&&*p=='{'&&!depth++){hash=1469598103934665603ULL;found=0;}
        if(depth){
            if(!text&&depth==1&&*p=='"'&&!strncmp(p,want.p,want.n))found=1;
            hash=(hash^(unsigned char)*p)*1099511628211ULL;
        }
        if(text&&*p=='\\'&&p[1]){p++;hash=(hash^(unsigned char)*p)*1099511628211ULL;continue;}
        if(*p=='"')text=!text;
        if(!text&&*p=='}'&&!--depth&&found)return hash|1;
    }
    return 0;
}
/* After what may change the accounts: a page whose account is gone or another one now asks again who it is. */
static void ws_accounts(const char *accounts){
    pthread_mutex_lock(&ws_mu);
    for(int i=0;i<ws_count;i++){
        WsPeer *c=ws_peers[i];
        if(c->email&&ws_account(accounts,c->email)!=c->who)ws_cut(c,1008);
    }
    ws_wake();
    pthread_mutex_unlock(&ws_mu);
}
static void ws_put(WsPeer *c,const void *data,size_t n){
    if(c->out_sent){memmove(c->out,c->out+c->out_sent,c->out_n-=c->out_sent);c->out_sent=0;}
    if(c->out_n+n>c->out_room){
        size_t room=c->out_n+n+1024;
        unsigned char *more=realloc(c->out,room);
        if(!more){c->gone=1;return;}
        c->out=more;c->out_room=room;
    }
    if(!c->out_n)c->moved=monotonic_seconds();
    memcpy(c->out+c->out_n,data,n);c->out_n+=n;
}
static void ws_enqueue(WsPeer *c,unsigned op,const unsigned char *data,size_t n){
    if(c->closing&&op!=8)return;
    if(op!=8&&c->out_n-c->out_sent+n>WS_WAITING){ws_cut(c,1013);return;}
    unsigned char head[4]={(unsigned char)(0x80|op),(unsigned char)n};
    size_t h=2;
    if(n>125){head[1]=126;head[2]=(unsigned char)(n>>8);head[3]=(unsigned char)n;h=4;}
    ws_put(c,head,h);if(n)ws_put(c,data,n);
}
static void ws_deliver(WsPeer *from,const unsigned char *data,size_t n){
    for(int i=0;i<ws_count;i++)
        if(ws_peers[i]!=from&&!strcmp(from->room,ws_peers[i]->room))ws_enqueue(ws_peers[i],1,data,n);
}
/* One frame of what arrived: 1 read, 0 not all of it is here, below 0 the code to close with. */
static int ws_read_frame(WsPeer *c){
    unsigned char *in=c->in;
    if(c->in_n<2)return 0;
    unsigned op=in[0]&15,last=in[0]&0x80;
    size_t size=in[1]&127,h=2;
    if((in[0]&0x70)||!(in[1]&0x80))return -1002;
    if(op>=8&&(!last||size>125))return -1002;
    if(op==2)return -1003;
    if((op>2&&op<8)||op>10||(op==1&&c->in_parts)||(!op&&!c->in_parts))return -1002;
    if(size==127)return -1009;
    if(size==126){
        if(c->in_n<4)return 0;
        size=((unsigned)in[2]<<8)|in[3];h=4;
        if(size<126)return -1002;
    }
    if(size>WS_PAYLOAD||(op<8&&c->part_n+size>WS_PAYLOAD))return -1009;
    if(c->in_n<h+4+size)return 0;
    unsigned char *data=in+h+4;
    for(size_t i=0;i<size;i++)data[i]^=in[h+(i&3)];
    if(op==8){
        if(size==1)return -1002;
        int code=size?((int)data[0]<<8)|data[1]:1000;
        if(code<1000||code>=5000||(code>=1004&&code<=1006)||(code>=1015&&code<3000))return -1002;
        if(size>=2&&!ws_utf8(data+2,size-2))return -1007;
        return -code;
    }
    if(op==9)ws_enqueue(c,10,data,size);
    else if(op<8){
        if(c->in_parts||!last){
            if(!c->part&&!(c->part=malloc(WS_PAYLOAD)))return -1011;
            memcpy(c->part+c->part_n,data,size);c->part_n+=size;
            c->in_parts=!last;
        }
        if(last){
            int whole=op==1;
            const unsigned char *all=whole?data:c->part;
            size_t n=whole?size:c->part_n;
            c->part_n=0;
            if(!ws_utf8(all,n))return -1007;
            ws_deliver(c,all,n);
        }
    }
    size_t used=h+4+size;
    memmove(in,in+used,c->in_n-=used);
    return 1;
}
/* What reading or writing without waiting came to: above 0 so many bytes, 0 later, -1 the socket is gone. */
static ptrdiff_t ws_moved(WsPeer *c,ptrdiff_t got){
    if(got>0)return got;
    if(c->ssl){
        int why=pl_tls.error(c->ssl,(int)got);
        return why==2||why==3||(why==5&&got<0&&errno==EINTR)?0:-1;
    }
    if(!got)return -1;
    int error=pl_socket_last_error();
    return error==PL_SOCKET_AGAIN||error==PL_SOCKET_INTERRUPTED?0:-1;
}
static void ws_hear(WsPeer *c,double now){
    while(!c->closing&&!c->gone){
        size_t room=WS_PAYLOAD+8-c->in_n;
        if(c->ssl)pl_tls.clear_errors();
        ptrdiff_t got=ws_moved(c,c->ssl?pl_tls.read(c->ssl,c->in+c->in_n,(int)room):pl_socket_receive(c->fd,c->in+c->in_n,room,0));
        if(got<0)c->gone=1;
        if(got<=0)return;
        if(!c->in_n&&!c->in_parts)c->began=now;
        c->in_n+=(size_t)got;c->heard=now;c->asked=0;
        int parsed;
        while(!c->closing&&(parsed=ws_read_frame(c))){
            if(now-c->burst_at>=1){c->burst=0;c->burst_at=now;}
            if(parsed>0&&++c->burst>WS_BURST)parsed=-1008;
            if(parsed<0)ws_cut(c,-parsed);
            c->began=now;
        }
    }
}
static void ws_say(WsPeer *c,double now){
    while(c->out_sent<c->out_n&&!c->gone){
        size_t n=c->out_n-c->out_sent;
        if(c->ssl)pl_tls.clear_errors();
        ptrdiff_t went=ws_moved(c,c->ssl?pl_tls.write(c->ssl,c->out+c->out_sent,(int)n):pl_socket_send(c->fd,c->out+c->out_sent,n));
        if(went<0)c->gone=1;
        if(went<=0)return;
        c->out_sent+=(size_t)went;c->moved=now;
    }
    c->out_n=c->out_sent=0;
}
/* A page that sends nothing for a while is asked whether it is still there: browsers answer by themselves. */
static void ws_turn(WsPeer *c,int ready,double now){
    if(ready&&!c->closing)ws_hear(c,now);
    if(!c->closing){
        if((c->in_n||c->in_parts)&&now-c->began>=10)ws_cut(c,1008);
        else if(now-c->heard>=60)c->gone=1;
        else if(now-c->heard>=25&&!c->asked){c->asked=1;ws_enqueue(c,9,NULL,0);}
    }
    if(c->closing&&!c->said){
        unsigned char code[2]={(unsigned char)(c->closing>>8),(unsigned char)c->closing};
        ws_enqueue(c,8,code,2);c->said=1;c->began=now;
    }
    ws_say(c,now);
    if(c->out_n&&now-c->moved>=(c->said?1:10))c->gone=1;
    if(c->said==1&&!c->out_n){
        /* Closing with something unread would take back the code just sent: read on until the page has closed too. */
        if(c->ssl)pl_tls.shutdown(c->ssl);
        pl_socket_end_sending(c->fd);
        c->said=2;
    }else if(c->said==2&&ready){
        ptrdiff_t got=pl_socket_receive(c->fd,c->in,WS_PAYLOAD,0);
        int error=got<0?pl_socket_last_error():0;
        if(!got||(got<0&&error!=PL_SOCKET_AGAIN&&error!=PL_SOCKET_INTERRUPTED))c->gone=1;
    }
    if(c->said&&now-c->began>=2)c->gone=1;
}
static void *ws_serve(void *unused){
    (void)unused;
    pl_pollfd *wait=NULL;
    int waits=0;
    pthread_mutex_lock(&ws_mu);
    for(;;){
        if(ws_count+1>waits){
            pl_pollfd *more=realloc(wait,(size_t)(ws_count+64)*sizeof *wait);
            if(more){wait=more;waits=ws_count+64;}
        }
        int n=ws_count<waits?ws_count:waits-1;
        int soon=0;
        for(int i=0;i<n;i++){
            WsPeer *c=ws_peers[i];
            wait[i]=(pl_pollfd){c->fd,(short)((c->said==1?0:POLLIN)|(c->out_n?POLLOUT:0)),0};
            soon|=c->closing&&!c->said;
        }
        pthread_mutex_unlock(&ws_mu);
        pl_wait_or_wake(wait,(unsigned)n,soon?0:n?1000:60000);
        pthread_mutex_lock(&ws_mu);
        double now=monotonic_seconds();
        for(int i=n-1;i>=0;i--){                    /* only this thread takes sockets out; new ones come at the end */
            WsPeer *c=ws_peers[i];
            ws_turn(c,wait[i].revents!=0,now);
        }
        for(int i=ws_count-1;i>=0;i--){
            WsPeer *c=ws_peers[i];
            if(!c->gone&&c->out_n)ws_say(c,now);    /* what a later page of this turn sent it */
            if(!c->gone)continue;
            ws_peers[i]=ws_peers[--ws_count];
            close_stream(c->fd,c->ssl);
            free(c->in);free(c->part);free(c->out);free(c->email);free(c);
        }
        if(!ws_count)pthread_cond_broadcast(&ws_empty);
    }
    return NULL;
}
static void ws_start(void){
    pthread_t t;
    if(pl_wake_setup()||pthread_create(&t,NULL,ws_serve,NULL))return;
    pthread_detach(t);
    ws_running=1;
}
static void ws_shutdown(void){
    pthread_mutex_lock(&ws_mu);
    ws_stopping=1;
    for(int i=0;i<ws_count;i++)ws_cut(ws_peers[i],1001);
    ws_wake();
    while(ws_count)pthread_cond_wait(&ws_empty,&ws_mu);
    pthread_mutex_unlock(&ws_mu);
}
static char *ws_error(int code,const char *body){
    status=code;forced_type=api_json_type;buf_puts(&page,body);return pl_strdup("");
}
/* Whether the page that asks is one of this site's own: browsers always say where it is from. */
static int ws_own_page(void){
    const char *host=pl_request_header("Host"),*origin=pl_request_header("Origin"),*said=public_origin();
    char expected[300];
    if(!said){
        size_t n=strlen(host);
        if(!n||n>255||strspn(host,"abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789.-_:[]")!=n)return 0;
        snprintf(expected,sizeof expected,"http%s://%s",rq->ssl?"s":"",host);
        said=expected;
    }
    return !strcasecmp(origin,said);
}
static char *ws_open(const char *room,const char *accounts,const char *email){
    const char *key=pl_request_header("Sec-WebSocket-Key");
    char offer[96];
    snprintf(offer,sizeof offer,"plain.live, plain.csrf.%s",rq->token);
    if(cookie||!ws_own_page()||!pl_secret_eq(pl_request_header("Sec-WebSocket-Protocol"),offer))
        return ws_error(403,"{\"error\":\"Forbidden\"}");
    if(rq->raw_len||req.n!=(size_t)(rq->headers_end-req.p+4)||
       !ws_token(pl_request_header("Connection"),"upgrade")||
       strcasecmp(pl_request_header("Upgrade"),"websocket")||
       strcmp(pl_request_header("Sec-WebSocket-Version"),"13")||!ws_key(key))
        return ws_error(400,"{\"error\":\"Invalid WebSocket upgrade\"}");
    static pthread_once_t once=PTHREAD_ONCE_INIT;
    pthread_once(&once,ws_start);
    WsPeer *c=calloc(1,sizeof *c);
    if(c)c->in=malloc(WS_PAYLOAD+8);
    if(!c||!c->in||(accounts&&!(c->email=strdup(email)))||!ws_running||!take_stream()){
        if(c){free(c->in);free(c->email);free(c);}
        return ws_error(503,"{\"error\":\"WebSocket unavailable\"}");
    }
    c->fd=client;c->ssl=rq->ssl;c->visitor=rq->visitor;
    c->heard=c->began=c->burst_at=c->moved=monotonic_seconds();
    snprintf(c->room,sizeof c->room,"%s",room);
    if(accounts)c->who=ws_account(accounts,email);
    char accept[29],header[256];
    ws_accept_key(accept,key);
    int n=snprintf(header,sizeof header,
        "HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
        "Sec-WebSocket-Accept: %s\r\nSec-WebSocket-Protocol: plain.live\r\n\r\n",accept);
    ws_put(c,header,(size_t)n);
    pthread_mutex_lock(&ws_mu);
    if(ws_count==ws_room){
        WsPeer **more=realloc(ws_peers,(size_t)(ws_room+64)*sizeof *more);
        if(more){ws_peers=more;ws_room+=64;}
    }
    if(ws_stopping||ws_count==ws_room||pl_socket_nonblocking(client,1)<0){
        pthread_mutex_unlock(&ws_mu);
        give_stream_back();
        free(c->in);free(c->out);free(c->email);free(c);
        return ws_error(503,"{\"error\":\"WebSocket unavailable\"}");
    }
    ws_peers[ws_count++]=c;
    client=PL_SOCKET_INVALID;handled=1;status=101;
    ws_wake();
    pthread_mutex_unlock(&ws_mu);
    return pl_strdup("");
}
