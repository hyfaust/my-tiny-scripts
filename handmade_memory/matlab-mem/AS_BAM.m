% m为基材热导率,f为填料体积分数
function k=AS_BAM(m,f,a) 
m=sym(m);
c1=1+2*a;
c2=1-a;
k=zeros(1,length(f));
for i=1:length(f)
    k(i)=double(m*(c1+2*f(i)*c2)/(c1-f(i)*c2)); %求解对应f的k
end
