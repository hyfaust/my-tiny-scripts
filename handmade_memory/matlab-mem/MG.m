% m为基材热导率,p为填料热导率,f为填料体积分数
function k=MG(p,m,f,a)
m=sym(m);
p=sym(p); 
k=zeros(1,length(f)); 
c1=p*(1+2*a)+2*m;
c2=p*(1-a)-m;
for i=1:length(f)
    k(i)=double(m*(c1+2*f(i)*c2)/(c1-f(i)*c2));
end