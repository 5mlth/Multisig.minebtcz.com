const fs=require('fs'),vm=require('vm'),assert=require('assert');
const s=fs.readFileSync(process.argv[2],'utf8');
const code=s.slice(s.indexOf('function contactIcon(kind,status,title)'),s.indexOf('function rememberBridgeContactStatuses(data)'));
const ctx=vm.createContext({make:(tag,cls)=>({cls,children:[],dataset:{},setAttribute(){},append(...x){this.children.push(...x)}})});
vm.runInContext("let zContactReady=new Map([['K1',true],['K5',true],['K2',false],['K3',false],['K4',false]]),zContactVerified=new Map([['K1',true]]),zContactRegistration=new Map([['K2','registered'],['K3','reconfirm'],['K4','missing']]),zBridgeOnline=true;"+code,ctx);
for(const [user,email,expected] of [['K5','unverified',['pending','ready']],['K1','current',['ready','ready']],['K2','missing',['muted','pending']],['K3','reconfirm',['pending','pending']],['K4','missing',['muted','muted']]]){
 const result=vm.runInContext('contactStatusBadges('+JSON.stringify(user)+','+JSON.stringify(email)+')',ctx);
 assert.deepStrictEqual(result.children.map(x=>x.cls.split(' ').pop()),expected.map(x=>'contact-'+x));
 if(user==='K5')assert.match(result.children[1].title,/not verified/);
}
assert(s.includes("h.emergencyContactStatus||(h.emergencyContactActive?'current':'missing')"));
assert(s.includes("c.status==='current'||emergencyZContacts.has(c.user)"));
console.log('5 icon state scenarios passed; permission condition unchanged');
