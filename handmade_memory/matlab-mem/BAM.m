% p为填料热导率,m为基材热导率,f为填料体积分数,r为界面热阻,d为颗粒直径
function dou=BAM(p,m,f,a) 
c1=(1+2*a)/(1-a);
c2=3/(1-a);
an=zeros(1,length(f));
syms k;
;%预分配计算结果数组以提高运算速率
for i=1:length(f)
    eq(i)=(1-f(i))^3-(m/k)^c1*((k-p)/(m-k))^c2;
    an(i)=vpasolve(eq(i)==0,k); %求解对应f的k
end
dou=an;